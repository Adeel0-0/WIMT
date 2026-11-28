"""Crowd reports (card C22, design §11 + §16).

Riders can say "my train is stopped / moving slowly / crowded near X". These reports are
QUARANTINED: they are never written to the event lake, never become actuals or training
labels, and never change a forecast. They exist only as an unverified map overlay
(`recent()`), upgraded to "corroborated" when independent evidence agrees.

Rules (all times are the request's simulated/replay instant `at`, not wall time):

* Plausibility — the run must exist (unknown run -> KeyError) and be `running` at `at`, and
  `near_station` must be on its route between the last passed stop and the next
  `LOOKAHEAD_STOPS` (3) stops. Otherwise the report is returned with status "rejected"
  (reason "implausible location" / "run is not running (<status>)") and is NOT stored.
* Privacy — the client's opaque `reporter` id is stored only as
  HMAC-SHA256(salt, reporter) (truncated hex). Salt = `salt` arg, else env `TLE_SALT`, else a
  random per-process value (hashes then do not survive a restart, which is fine for a
  7-day overlay). The raw id is never stored or returned. Locations are station-granular
  (coarser than the ~500 m rounding in §16); no lat/lon is accepted. The free-text `note`
  is kept server-side only and is never returned.
* Dedupe — the same reporter repeating the same run+kind+station within `DEDUPE_MIN` (15)
  returns the existing report unchanged (idempotent; no new record, no 429).
* Rate limit — otherwise, a second accepted report by the same reporter on the same run
  within `RATE_LIMIT_MIN` (5) raises `RateLimited` (HTTP 429). Rejected reports are not
  stored and do not count.
* Corroboration (either rule):
  1. Crowd: >= 2 DISTINCT reporter hashes reported the same run + kind within
     `CORROBORATE_MIN` (15) of each other, at the same or adjacent route stations
     (route-index distance <= 1). All reports in that cluster become "corroborated" and
     carry `n_reporters` = distinct reporters in the cluster.
  2. Official: for kind "stopped" / "moving_slowly", at submit time we remember the first
     not-yet-passed stop at or after `near_station` (the "target") and the upper edge of its
     forecast window then. If a later official observation (visible in `run_view` at the
     query instant, i.e. as-of, no look-ahead) shows the train arrived at the target AFTER
     that window's upper edge, the delay the rider reported is confirmed -> "corroborated"
     ("confirmed by official arrival ..."). Arrival inside the window leaves it unverified.
     "crowded" / "other" can only be crowd-corroborated.
* Retention — reports older than `RETENTION_DAYS` (7) of simulated time are deleted on every
  submit / read (`purge(at)`).

* Change feed (card C30) - every accepted report and every status change (crowd or official
  corroboration) is appended to a small in-memory change log tagged with the replay session
  that submitted the report. The SSE stream reads it with `changes_since(cursor, session)` and
  publishes `crowd.report` events on that session's stream.
* Persistence (card C30) - with `store_path` (the API uses env TLE_RIDER_DB, default
  data/rider.db) reports are kept in SQLite table `crowd_reports` and reloaded on start, so the
  overlay survives a restart. Retention is unchanged (purged rows are deleted from the table).
  When no `salt`/TLE_SALT is given, the random salt is stored in the same DB (`rider_meta`) so
  reporter hashes (dedupe, rate limit, corroboration) still match after a restart.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import secrets
import sqlite3
import threading
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from tle.rider.contract import CrowdReport, CrowdReportRequest
from tle.serve.contract import RunView, ServeEngine

LOOKAHEAD_STOPS = 3
RATE_LIMIT_MIN = 5.0
DEDUPE_MIN = 15.0
CORROBORATE_MIN = 15.0
RETENTION_DAYS = 7
RECENT_MIN = 180.0          # default look-back for the map overlay
OFFICIAL_KINDS = {"stopped", "moving_slowly"}
CHANGE_LOG = 1000           # change-feed entries kept in memory (SSE cursor)


class RateLimited(Exception):
    """Same reporter reported the same run less than RATE_LIMIT_MIN ago."""

    def __init__(self, retry_after_s: int):
        super().__init__(f"one report per {RATE_LIMIT_MIN:.0f} min per train; "
                         f"retry in {retry_after_s} s")
        self.retry_after_s = retry_after_s


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


@dataclass
class _Rec:
    report_id: str
    run_id: str
    kind: str
    near_station: str
    route_idx: int
    reported_at: datetime
    reporter_hash: str
    note: str | None = None
    status: str = "unverified"
    reason: str | None = None
    n_reporters: int = 1
    target_station: str | None = None       # official-confirmation target stop
    target_hi: datetime | None = None       # its forecast window upper edge at report time
    cluster: set[str] = field(default_factory=set)
    session: str | None = None              # replay session that submitted it (SSE routing)

    def to_json(self) -> str:
        d = asdict(self)
        d["cluster"] = sorted(self.cluster)
        for k in ("reported_at", "target_hi"):
            d[k] = d[k].isoformat() if d[k] is not None else None
        return json.dumps(d)

    @classmethod
    def from_json(cls, text: str) -> "_Rec":
        d = json.loads(text)
        d["cluster"] = set(d.get("cluster") or ())
        for k in ("reported_at", "target_hi"):
            d[k] = _utc(datetime.fromisoformat(d[k])) if d.get(k) else None
        return cls(**d)

    def view(self) -> CrowdReport:
        return CrowdReport(report_id=self.report_id, run_id=self.run_id, kind=self.kind,
                           near_station=self.near_station, reported_at=self.reported_at,
                           status=self.status, reason=self.reason, n_reporters=self.n_reporters)


class CrowdService:
    def __init__(self, engine: ServeEngine, salt: str | bytes | None = None,
                 store_path: str | Path | None = None):
        self.engine = engine
        self._lock = threading.RLock()
        self._recs: list[_Rec] = []
        self._changes: deque = deque(maxlen=CHANGE_LOG)    # (seq, session, CrowdReport)
        self._seq = 0
        self._db: sqlite3.Connection | None = None
        if store_path is not None:
            p = Path(store_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            self._db = sqlite3.connect(str(p), check_same_thread=False)
            self._db.execute("CREATE TABLE IF NOT EXISTS crowd_reports ("
                             "report_id TEXT PRIMARY KEY, reported_at TEXT NOT NULL, body TEXT NOT NULL)")
            self._db.execute("CREATE TABLE IF NOT EXISTS rider_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
            self._db.commit()
        if salt is None:
            salt = os.environ.get("TLE_SALT") or self._stored_salt() or secrets.token_hex(16)
        self._salt = salt.encode() if isinstance(salt, str) else salt
        if self._db is not None:
            self._recs = [_Rec.from_json(b) for (b,) in
                          self._db.execute("SELECT body FROM crowd_reports ORDER BY reported_at")]

    # -- persistence --------------------------------------------------------------------
    def _stored_salt(self) -> str | None:
        """Random salt kept in the rider DB so hashes survive restarts (no TLE_SALT given)."""
        if self._db is None:
            return None
        row = self._db.execute("SELECT v FROM rider_meta WHERE k = 'crowd_salt'").fetchone()
        if row:
            return row[0]
        v = secrets.token_hex(16)
        self._db.execute("INSERT INTO rider_meta VALUES ('crowd_salt', ?)", (v,))
        self._db.commit()
        return v

    def _persist(self, *recs: _Rec) -> None:
        if self._db is None or not recs:
            return
        self._db.executemany("INSERT OR REPLACE INTO crowd_reports VALUES (?, ?, ?)",
                             [(r.report_id, r.reported_at.isoformat(), r.to_json()) for r in recs])
        self._db.commit()

    def close(self) -> None:
        if self._db is not None:
            self._db.close()
            self._db = None

    # -- change feed (SSE) --------------------------------------------------------------
    def _changed(self, rec: _Rec) -> None:
        """Caller holds the lock."""
        self._seq += 1
        self._changes.append((self._seq, rec.session, rec.view()))

    @property
    def cursor(self) -> int:
        return self._seq

    def changes_since(self, cursor: int, session: str | None,
                      stations: list[str] | None = None) -> tuple[int, list[CrowdReport]]:
        """New/changed reports submitted from `session` after `cursor` -> (new cursor, reports).
        Only the latest state of each report is returned, in change order."""
        sts = {s.upper() for s in stations} if stations else None
        with self._lock:
            latest: dict[str, CrowdReport] = {}
            for seq, sess, view in self._changes:
                if seq > cursor and sess == session and (sts is None or view.near_station in sts):
                    latest.pop(view.report_id, None)
                    latest[view.report_id] = view
            return self._seq, list(latest.values())

    def has_pending(self, session: str | None) -> bool:
        """Reports from `session` still waiting for an official arrival (rule 2)."""
        with self._lock:
            return any(r.session == session and r.status == "unverified" and r.target_hi
                       for r in self._recs)

    # -- privacy ------------------------------------------------------------------------
    def hash_reporter(self, reporter: str) -> str:
        return hmac.new(self._salt, reporter.encode(), hashlib.sha256).hexdigest()[:32]

    # -- retention ----------------------------------------------------------------------
    def purge(self, at: datetime) -> int:
        cutoff = _utc(at) - timedelta(days=RETENTION_DAYS)
        with self._lock:
            before = len(self._recs)
            self._recs = [r for r in self._recs if r.reported_at >= cutoff]
            n = before - len(self._recs)
            if n and self._db is not None:
                self._db.execute("DELETE FROM crowd_reports WHERE reported_at < ?",
                                 (cutoff.isoformat(),))
                self._db.commit()
            return n

    # -- submit -------------------------------------------------------------------------
    def submit(self, req: CrowdReportRequest, at: datetime,
               session: str | None = None) -> CrowdReport:
        at = _utc(req.at or at)
        self.purge(at)
        station = req.near_station.strip().upper()
        rv = self.engine.run_view(req.run_id, at)          # KeyError -> unknown run (404)
        rid = "cr_" + secrets.token_hex(6)

        def rejected(reason: str) -> CrowdReport:
            return CrowdReport(report_id=rid, run_id=rv.run_id, kind=req.kind, near_station=station,
                               reported_at=at, status="rejected", reason=reason)

        if rv.status != "running":
            return rejected(f"run is not running ({rv.status})")
        route = [s.station for s in rv.stops]
        passed = [i for i, s in enumerate(rv.stops) if s.status == "passed"]
        lo = passed[-1] if passed else 0
        allowed = route[lo: lo + 1 + LOOKAHEAD_STOPS]
        if station not in allowed:
            return rejected("implausible location")
        idx = route.index(station)
        h = self.hash_reporter(req.reporter)

        with self._lock:
            mine = [r for r in self._recs if r.reporter_hash == h and r.run_id == rv.run_id]
            for r in mine:
                if (r.kind == req.kind and r.near_station == station
                        and abs((at - r.reported_at).total_seconds()) <= DEDUPE_MIN * 60):
                    return r.view()                           # dedupe: idempotent
            for r in mine:
                dt = abs((at - r.reported_at).total_seconds())
                if dt < RATE_LIMIT_MIN * 60:
                    raise RateLimited(max(1, math.ceil(RATE_LIMIT_MIN * 60 - dt)))
            rec = _Rec(report_id=rid, run_id=rv.run_id, kind=req.kind, near_station=station,
                       route_idx=idx, reported_at=at, reporter_hash=h, note=req.note,
                       session=session)
            if req.kind in OFFICIAL_KINDS:
                self._set_target(rec, rv, idx)
            self._recs.append(rec)
            changed = self._corroborate_crowd(rec)
            self._changed(rec)
            for r in changed:
                if r is not rec:
                    self._changed(r)
            self._persist(rec, *changed)
            return rec.view()

    @staticmethod
    def _set_target(rec: _Rec, rv: RunView, idx: int) -> None:
        for s in rv.stops[idx:]:
            if s.status != "passed":
                if s.forecast is not None and s.forecast.window is not None:
                    rec.target_station, rec.target_hi = s.station, s.forecast.window.hi
                return

    def _corroborate_crowd(self, new: _Rec) -> list[_Rec]:
        """Rule 1 (caller holds the lock). Returns the reports whose state changed."""
        peers = [r for r in self._recs
                 if r.run_id == new.run_id and r.kind == new.kind
                 and abs(r.route_idx - new.route_idx) <= 1
                 and abs((r.reported_at - new.reported_at).total_seconds()) <= CORROBORATE_MIN * 60]
        hashes = {r.reporter_hash for r in peers}
        if len(hashes) < 2:
            return []
        before = {r.report_id: (r.status, r.n_reporters) for r in peers}
        for r in peers:
            r.cluster |= hashes
        n = len(set().union(*(r.cluster for r in peers)))
        for r in peers:
            r.status, r.n_reporters = "corroborated", max(r.n_reporters, n)
            if not (r.reason or "").startswith("confirmed by official"):
                r.reason = (f"corroborated by {r.n_reporters} independent reporters within "
                            f"{CORROBORATE_MIN:.0f} min at the same or adjacent stations")
        return [r for r in peers if before[r.report_id] != (r.status, r.n_reporters)]

    def check_official(self, at: datetime, session: str | None = None) -> None:
        """Run rule 2 for one session's pending reports (called by the SSE stream)."""
        self._corroborate_official(_utc(at), session=session, only_session=True)

    def _corroborate_official(self, at: datetime, session: str | None = None,
                              only_session: bool = False) -> None:
        """Rule 2: check pending targets against official observations visible at `at`."""
        with self._lock:
            pending = [r for r in self._recs if r.status == "unverified" and r.target_hi
                       and r.reported_at <= at and (not only_session or r.session == session)]
        views: dict[str, RunView] = {}
        for r in pending:
            if r.run_id not in views:
                try:
                    views[r.run_id] = self.engine.run_view(r.run_id, at)
                except (KeyError, ValueError):
                    continue
            stop = next((s for s in views[r.run_id].stops if s.station == r.target_station), None)
            if stop is None or stop.actual_arr is None:
                continue
            if stop.actual_arr > r.target_hi:
                late = (stop.actual_arr - r.target_hi).total_seconds() / 60
                with self._lock:
                    r.status = "corroborated"
                    r.reason = (f"confirmed by official arrival at {r.target_station} "
                                f"{late:.0f} min after the forecast window at report time")
                    self._changed(r)
                    self._persist(r)
            else:
                with self._lock:
                    r.target_hi = None      # arrived on time: stays unverified, stop checking
                    r.reason = (f"official arrival at {r.target_station} was within the "
                                "forecast window; not confirmed")
                    self._persist(r)

    # -- read ---------------------------------------------------------------------------
    def recent(self, stations: list[str] | None, at: datetime,
               window_min: float = RECENT_MIN) -> list[CrowdReport]:
        """Overlay feed: reports at `stations` made in (at - window_min, at] (as-of: no
        reports from the replay future), corroborated first, then newest first."""
        at = _utc(at)
        self.purge(at)
        self._corroborate_official(at)
        sts = {s.upper() for s in stations} if stations else None
        lo = at - timedelta(minutes=window_min)
        with self._lock:
            rows = [r for r in self._recs if lo < r.reported_at <= at
                    and (sts is None or r.near_station in sts)]
            rows.sort(key=lambda r: (r.status != "corroborated", -r.reported_at.timestamp(),
                                     r.report_id))
            return [r.view() for r in rows]

    def __len__(self) -> int:
        return len(self._recs)
