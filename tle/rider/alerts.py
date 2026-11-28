"""Rider alerts (design §11, card C20).

    AlertService(engine, store_path=None, channels=None)
      .subscribe(req, now)              -> Subscription
      .unsubscribe(sub_id) / .unsubscribe_token(token)
      .list(session)                    -> Subscription[]
      .has_subscriptions(session)       -> bool
      .evaluate(session_id, at)         -> AlertEvent[]   (called by the SSE stream each tick)
      .events(session)                  -> AlertEvent[]   (newest first; in-app history)

State machine per subscription (eta_change):

    IDLE ──Δeta ≥ threshold──▶ PENDING ──confirmed next issue──▶ SEND ──▶ COOLDOWN(10m) ──▶ IDLE
                                  └─────── reverted ──────────▶ IDLE

* The first evaluation only stores the baseline ETA (no message).
* `confirmations` = consecutive *distinct forecast issues* (fc_id) whose ETA differs from the
  last sent/baseline ETA by >= threshold. Re-reading the same issue on the next tick does not
  count. The final say is `tle.rider.policy.alert_should_fire` (user-owned; called, not edited).
* After a send: COOLDOWN for 10 simulated minutes, then IDLE against the new ETA.
* Dedupe per (sub, kind, ETA minute).
* Subscriptions expire at the end of the run + 1 h.

Other kinds:
* leave_by — fires once when now >= early bound - travel - 10 min buffer. The early bound is
  the low edge of the station's arrival window (the train cannot leave before it arrives).
  Suppressed while the forecast tier is STALE / DARK / EXCEPTION (ground rule).
* connection_risk — uses `tle.rider.connection.assess` when that module exists (lazy import;
  skipped gracefully when missing or failing); fires when the label worsens.

Privacy: Telegram chat ids are stored exactly as the user gave them (needed to deliver) and
only ever logged as a salted hash. Optional SQLite persistence (`store_path`; the API uses env
TLE_RIDER_DB, default data/rider.db): subscriptions, their state-machine memory (confirmations,
cooldown, dedupe keys, leave-by sent, last connection label) and the in-app alert history
(last IN_APP_KEEP per session) are reloaded on start, so a restart neither loses alerts nor
re-sends them. Expiry is unchanged (run end + 1 h; expired subscriptions stay listed).
"""
from __future__ import annotations

import hashlib
import importlib
import json
import logging
import secrets
import sqlite3
import threading
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

from tle.rider.contract import AlertEvent, Subscription, SubscriptionRequest
from tle.rider.policy import alert_should_fire
from tle.serve.contract import RunView, StopForecast, StopView

log = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30), "IST")
COOLDOWN = timedelta(minutes=10)
EXPIRY_AFTER_RUN = timedelta(hours=1)
LEAVE_BUFFER_MIN = 10.0
UNSUB_PATH = "/api/v1/alerts/unsubscribe/"
_LABEL_RANK = {"comfortable": 0, "tight": 1, "at_risk": 2, "missed": 3}
_LOG_SALT = secrets.token_bytes(16)
IN_APP_KEEP = 200            # alert events kept per session in the DB (= in-app ring size)


def hash_id(value: str | None) -> str:
    """Salted hash for logs (salt is per process, never persisted)."""
    if not value:
        return "-"
    return hashlib.sha256(_LOG_SALT + value.encode()).hexdigest()[:12]


def ist(dt: datetime | None) -> str:
    return "--:--" if dt is None else dt.astimezone(IST).strftime("%H:%M")


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


@dataclass
class _Track:
    """Mutable state-machine memory that is not part of the public Subscription shape."""
    token: str
    confirmations: int = 0
    last_fc_id: str | None = None
    cooldown_until: datetime | None = None
    sent_keys: set = field(default_factory=set)
    leave_sent: bool = False
    last_label: str | None = None

    def to_json(self) -> str:
        return json.dumps({
            "confirmations": self.confirmations, "last_fc_id": self.last_fc_id,
            "cooldown_until": self.cooldown_until.isoformat() if self.cooldown_until else None,
            "sent_keys": sorted(list(k) for k in self.sent_keys),
            "leave_sent": self.leave_sent, "last_label": self.last_label})

    @classmethod
    def from_json(cls, token: str, text: str | None) -> "_Track":
        tr = cls(token=token)
        if not text:
            return tr
        d = json.loads(text)
        tr.confirmations = int(d.get("confirmations") or 0)
        tr.last_fc_id = d.get("last_fc_id")
        cu = d.get("cooldown_until")
        tr.cooldown_until = _utc(datetime.fromisoformat(cu)) if cu else None
        tr.sent_keys = {tuple(k) for k in d.get("sent_keys") or ()}
        tr.leave_sent = bool(d.get("leave_sent"))
        tr.last_label = d.get("last_label")
        return tr


class AlertService:
    def __init__(self, engine, store_path: str | Path | None = None, channels: dict | None = None):
        from tle.rider.channels import InAppChannel  # noqa: PLC0415 — avoid import cycle

        self.engine = engine
        self.in_app = InAppChannel()
        self.channels: dict = {"in_app": self.in_app}
        if channels:
            self.channels.update(channels)
        self._subs: dict[str, Subscription] = {}
        self._track: dict[str, _Track] = {}
        self._by_token: dict[str, str] = {}
        self.deliveries: deque = deque(maxlen=500)      # (alert_id, channel, delivered, reason)
        self._lock = threading.RLock()
        self._saved_track: dict[str, str] = {}
        self._db: sqlite3.Connection | None = None
        if store_path is not None:
            p = Path(store_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            self._db = sqlite3.connect(str(p), check_same_thread=False)
            self._db.execute("CREATE TABLE IF NOT EXISTS subscriptions ("
                             "sub_id TEXT PRIMARY KEY, token TEXT UNIQUE, body TEXT NOT NULL)")
            cols = {r[1] for r in self._db.execute("PRAGMA table_info(subscriptions)")}
            if "track" not in cols:       # C20-era files had no state-machine column
                self._db.execute("ALTER TABLE subscriptions ADD COLUMN track TEXT")
            self._db.execute("CREATE TABLE IF NOT EXISTS alert_events ("
                             "alert_id TEXT PRIMARY KEY, session TEXT, at TEXT NOT NULL, "
                             "body TEXT NOT NULL)")
            self._db.commit()
            self._load()

    # ------------------------------------------------------------------ persistence
    def _load(self) -> None:
        self._saved_track: dict[str, str] = {}
        for sub_id, token, body, track in self._db.execute(
                "SELECT sub_id, token, body, track FROM subscriptions"):
            sub = Subscription.model_validate_json(body)
            self._subs[sub_id] = sub
            self._track[sub_id] = _Track.from_json(token, track)
            self._saved_track[sub_id] = self._track[sub_id].to_json()
            self._by_token[token] = sub_id
        for session, body in self._db.execute(
                "SELECT session, body FROM alert_events ORDER BY at, rowid"):
            self.in_app.store(session, AlertEvent.model_validate_json(body))

    def _save(self, sub: Subscription) -> None:
        if self._db is None:
            return
        tr = self._track[sub.sub_id]
        tj = tr.to_json()
        self._db.execute("INSERT OR REPLACE INTO subscriptions (sub_id, token, body, track) "
                         "VALUES (?, ?, ?, ?)", (sub.sub_id, tr.token, sub.model_dump_json(), tj))
        self._db.commit()
        self._saved_track[sub.sub_id] = tj

    def _save_track_if_changed(self, sub_id: str) -> None:
        if self._db is None or sub_id not in self._subs:
            return
        if self._track[sub_id].to_json() != self._saved_track.get(sub_id):
            self._save(self._subs[sub_id])

    def _save_event(self, session: str | None, ev: AlertEvent) -> None:
        if self._db is None:
            return
        self._db.execute("INSERT OR REPLACE INTO alert_events VALUES (?, ?, ?, ?)",
                         (ev.alert_id, session, ev.at.isoformat(), ev.model_dump_json()))
        # same cap as the in-app ring: keep the newest IN_APP_KEEP per session
        self._db.execute(
            "DELETE FROM alert_events WHERE session IS ? AND alert_id NOT IN ("
            "SELECT alert_id FROM alert_events WHERE session IS ? ORDER BY at DESC, rowid DESC "
            "LIMIT ?)", (session, session, IN_APP_KEEP))
        self._db.commit()

    def _drop(self, sub_id: str) -> None:
        if self._db is not None:
            self._db.execute("DELETE FROM subscriptions WHERE sub_id = ?", (sub_id,))
            self._db.commit()

    def close(self) -> None:
        if self._db is not None:
            self._db.close()
            self._db = None

    # ------------------------------------------------------------------ subscriptions
    def subscribe(self, req: SubscriptionRequest, now: datetime) -> Subscription:
        """Validate and store. KeyError = unknown run; ValueError = bad request."""
        now = _utc(now)
        if req.channel == "telegram" and not req.telegram_chat_id:
            raise ValueError("channel=telegram needs telegram_chat_id (send /start to the bot)")
        if req.kind == "leave_by" and req.travel_to_station_min is None:
            raise ValueError("kind=leave_by needs travel_to_station_min")
        if req.kind == "connection_risk" and not req.outbound_run_id:
            raise ValueError("kind=connection_risk needs outbound_run_id")
        if req.threshold_min <= 0:
            raise ValueError("threshold_min must be positive")
        view = self.engine.run_view(req.run_id, now)
        if self._stop(view, req.station) is None:
            raise ValueError(f"{req.station} is not a stop of {req.run_id}")
        if req.outbound_run_id:
            self.engine.run_view(req.outbound_run_id, now)     # KeyError if unknown
        sub = Subscription(**req.model_dump(), sub_id=secrets.token_urlsafe(8), created_at=now,
                           expires_at=self._run_end(view) + EXPIRY_AFTER_RUN)
        token = secrets.token_urlsafe(18)
        with self._lock:
            self._subs[sub.sub_id] = sub
            self._track[sub.sub_id] = _Track(token=token)
            self._by_token[token] = sub.sub_id
            self._save(sub)
        log.info("alert subscription %s run=%s station=%s kind=%s channel=%s chat=%s",
                 sub.sub_id, sub.run_id, sub.station, sub.kind, sub.channel,
                 hash_id(sub.telegram_chat_id))
        return sub

    def unsubscribe(self, sub_id: str) -> bool:
        with self._lock:
            sub = self._subs.pop(sub_id, None)
            if sub is None:
                return False
            tr = self._track.pop(sub_id, None)
            if tr:
                self._by_token.pop(tr.token, None)
            self._drop(sub_id)
        log.info("alert subscription %s removed", sub_id)
        return True

    def unsubscribe_token(self, token: str) -> Subscription | None:
        with self._lock:
            sub_id = self._by_token.get(token)
            sub = self._subs.get(sub_id) if sub_id else None
            if sub is None:
                return None
            self.unsubscribe(sub_id)
            return sub

    def token_for(self, sub_id: str) -> str:
        return self._track[sub_id].token

    def unsubscribe_url(self, sub_id: str) -> str:
        return UNSUB_PATH + self.token_for(sub_id)

    def get(self, sub_id: str) -> Subscription | None:
        return self._subs.get(sub_id)

    def list(self, session: str | None = None) -> list[Subscription]:
        with self._lock:
            subs = [s for s in self._subs.values() if session is None or s.session == session]
        return sorted(subs, key=lambda s: s.created_at)

    def has_subscriptions(self, session: str | None) -> bool:
        return any(s.session == session and s.state != "expired" for s in self._subs.values())

    def events(self, session: str | None) -> list[AlertEvent]:
        return self.in_app.list(session)

    # ------------------------------------------------------------------ evaluation
    def evaluate(self, session_id: str | None, at: datetime) -> list[AlertEvent]:
        at = _utc(at)
        out: list[AlertEvent] = []
        with self._lock:
            subs = [s for s in self._subs.values()
                    if s.session == session_id and s.state != "expired"]
            for sub in subs:
                if at >= sub.expires_at:
                    self._set(sub, state="expired")
                    continue
                try:
                    ev = self._eval_one(sub, at)
                except KeyError:
                    log.warning("alert %s: run %s not found at %s", sub.sub_id, sub.run_id, at)
                    continue
                if ev is not None:
                    out.append(self._deliver(self._subs.get(sub.sub_id, sub), ev))
                self._save_track_if_changed(sub.sub_id)
        return out

    def _set(self, sub: Subscription, **upd) -> Subscription:
        new = sub.model_copy(update=upd)
        self._subs[sub.sub_id] = new
        self._save(new)
        return new

    def _eval_one(self, sub: Subscription, at: datetime) -> AlertEvent | None:
        view = self.engine.run_view(sub.run_id, at)
        end = self._run_end(view) + EXPIRY_AFTER_RUN
        if view.status in ("not_started", "running") and end > sub.expires_at:
            sub = self._set(sub, expires_at=end)  # a late-running train keeps its alerts
        stop = self._stop(view, sub.station)
        fc = stop.forecast if stop else None
        if sub.kind == "eta_change":
            return self._eval_eta(sub, view, fc, at)
        if sub.kind == "leave_by":
            return self._eval_leave_by(sub, view, stop, fc, at)
        return self._eval_connection(sub, view, at)

    # eta_change -------------------------------------------------------------------
    def _eval_eta(self, sub: Subscription, view: RunView, fc: StopForecast | None,
                  at: datetime) -> AlertEvent | None:
        tr = self._track[sub.sub_id]
        if fc is None or fc.eta is None:          # passed, DARK or EXCEPTION: nothing to compare
            return None
        if sub.last_sent_eta is None:             # first look: baseline only
            self._set(sub, last_sent_eta=fc.eta, state="idle")
            tr.last_fc_id = fc.fc_id
            return None
        if sub.state == "cooldown":
            if tr.cooldown_until is not None and at < tr.cooldown_until:
                return None
            sub = self._set(sub, state="idle")
            tr.confirmations, tr.cooldown_until = 0, None
        ref = datetime(sub.created_at.year, sub.created_at.month, sub.created_at.day, tzinfo=UTC)
        prev_min = (sub.last_sent_eta - ref).total_seconds() / 60.0
        new_min = (fc.eta - ref).total_seconds() / 60.0
        moved = abs(new_min - prev_min) >= sub.threshold_min
        if not moved:
            if sub.state == "pending":            # reverted
                sub = self._set(sub, state="idle")
            tr.confirmations = 0
            tr.last_fc_id = fc.fc_id
            return None
        if fc.fc_id != tr.last_fc_id or tr.confirmations == 0:
            tr.confirmations += 1
            tr.last_fc_id = fc.fc_id
        if sub.state == "idle":
            sub = self._set(sub, state="pending")
        if not alert_should_fire(prev_min, new_min, sub.threshold_min, tr.confirmations):
            return None
        key = ("eta_change", fc.eta.strftime("%Y-%m-%dT%H:%M"))
        prev_eta = sub.last_sent_eta
        tr.confirmations = 0
        tr.cooldown_until = at + COOLDOWN
        self._set(sub, state="cooldown", last_sent_eta=fc.eta)
        if key in tr.sent_keys:
            return None
        tr.sent_keys.add(key)
        win = f" (window {ist(fc.window.lo)}–{ist(fc.window.hi)})" if fc.window else ""
        direction = "later" if fc.eta > prev_eta else "earlier"
        mins = abs(round((fc.eta - prev_eta).total_seconds() / 60))
        body = (f"{view.train_no} to {sub.station} now expected {ist(fc.eta)}{win}, "
                f"was {ist(prev_eta)}.{self._last_report(view)}")
        return self._event(sub, at, "eta_change",
                           f"{view.train_no} at {sub.station}: {mins} min {direction}", body)

    # leave_by ---------------------------------------------------------------------
    def _eval_leave_by(self, sub: Subscription, view: RunView, stop: StopView | None,
                       fc: StopForecast | None, at: datetime) -> AlertEvent | None:
        tr = self._track[sub.sub_id]
        if tr.leave_sent or fc is None:
            return None
        if fc.tier in ("STALE", "DARK", "EXCEPTION") or fc.window is None or fc.eta is None:
            return None                           # ground rule: no leave-by advice on stale data
        early = fc.window.lo
        leave_at = early - timedelta(minutes=(sub.travel_to_station_min or 0) + LEAVE_BUFFER_MIN)
        if at < leave_at:
            return None
        tr.leave_sent = True
        key = ("leave_by", early.strftime("%Y-%m-%dT%H:%M"))
        if key in tr.sent_keys:
            return None
        tr.sent_keys.add(key)
        travel = round(sub.travel_to_station_min or 0)
        body = (f"Leave by {ist(leave_at)} for {view.train_no} at {sub.station}. "
                f"Based on the early end of its arrival window ({ist(early)}; expected {ist(fc.eta)}, "
                f"window {ist(fc.window.lo)}–{ist(fc.window.hi)}), your {travel} min to the "
                f"station and a {LEAVE_BUFFER_MIN:.0f} min buffer.{self._last_report(view)}")
        return self._event(sub, at, "leave_by", f"Time to leave for {view.train_no}", body)

    # connection_risk --------------------------------------------------------------
    def _eval_connection(self, sub: Subscription, view: RunView, at: datetime) -> AlertEvent | None:
        try:   # optional sibling card (C19); looked up via sys.modules so it can be swapped
            connection = importlib.import_module("tle.rider.connection")
        except ImportError:
            return None
        assess = getattr(connection, "assess", None)
        if assess is None:
            return None
        from tle.rider.contract import ConnectionRequest  # noqa: PLC0415

        req = ConnectionRequest(inbound_run_id=sub.run_id, outbound_run_id=sub.outbound_run_id,
                                station=sub.station, walk_min=sub.walk_min, at=at)
        try:
            cv = assess(self.engine, req, at)
        except Exception:  # noqa: BLE001 — a sibling module failing must not break the stream
            log.debug("connection.assess failed for %s", sub.sub_id, exc_info=True)
            return None
        label = getattr(cv, "label", None)
        tr = self._track[sub.sub_id]
        if label not in _LABEL_RANK:
            return None
        prev, tr.last_label = tr.last_label, label
        if prev is None or _LABEL_RANK[label] <= _LABEL_RANK[prev]:
            return None
        key = ("connection_risk", label)
        if key in tr.sent_keys:
            return None
        tr.sent_keys.add(key)
        words = label.replace("_", " ")
        margin = ""
        if getattr(cv, "margin_worst_min", None) is not None:
            margin = f" Worst-case slack {cv.margin_worst_min:.0f} min after {sub.walk_min:.0f} min walking."
        body = (f"Your connection at {sub.station} from {view.train_no} is now {words} "
                f"(was {prev.replace('_', ' ')}).{margin}{self._last_report(view)}")
        return self._event(sub, at, "connection_risk",
                           f"Connection at {sub.station}: {words}", body)

    # helpers ----------------------------------------------------------------------
    @staticmethod
    def _stop(view: RunView, station: str) -> StopView | None:
        return next((s for s in view.stops if s.station == station), None)

    @staticmethod
    def _run_end(view: RunView) -> datetime:
        last = view.stops[-1] if view.stops else None
        cands = []
        if last is not None:
            cands = [t for t in (last.sched_arr, last.actual_arr,
                                  last.forecast.eta if last.forecast else None,
                                  last.forecast.carry_forward if last.forecast else None) if t]
        return max(_utc(t) for t in cands) if cands else _utc(view.as_of)

    @staticmethod
    def _last_report(view: RunView) -> str:
        ev = view.evidence
        if ev is None:
            return ""
        verb = "left" if ev.event == "DEP" else "reached"
        return f" Last report: {verb} {ev.station} {ist(ev.at)}."

    def _event(self, sub: Subscription, at: datetime, kind: str, title: str, body: str) -> AlertEvent:
        return AlertEvent(alert_id=secrets.token_urlsafe(8), sub_id=sub.sub_id, at=at, kind=kind,
                          title=title, body=body, run_id=sub.run_id, station=sub.station,
                          channel=sub.channel, delivered=False,
                          unsubscribe_url=self.unsubscribe_url(sub.sub_id))

    def _deliver(self, sub: Subscription, ev: AlertEvent) -> AlertEvent:
        ch = self.channels.get(sub.channel)
        if ch is None:
            delivered, reason = False, f"channel {sub.channel} not configured"
        else:
            delivered, reason = ch.send(sub, ev)
        ev = ev.model_copy(update={"delivered": delivered})
        self.in_app.store(sub.session, ev)        # every alert is also visible in-app
        self._save_event(sub.session, ev)
        self.deliveries.append((ev.alert_id, sub.channel, delivered, reason))
        log.info("alert %s sub=%s kind=%s channel=%s delivered=%s reason=%s chat=%s",
                 ev.alert_id, sub.sub_id, ev.kind, sub.channel, delivered, reason,
                 hash_id(sub.telegram_chat_id))
        return ev


def dump_event(ev: AlertEvent) -> dict:
    return json.loads(ev.model_dump_json())
