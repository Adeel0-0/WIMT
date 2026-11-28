"""C35: quota-aware call budget for the RailRadar API (implements contract.Budget).

Rules (every call counts, errors included, because RailRadar counts them):
  * day       = IST calendar day; counters reset at 00:00 IST.
  * daily cap = config.daily_budget calls in total.
  * detail    = on-demand train lookups, capped at config.detail_daily_cap. The detail share is
                reserved: board + exceptions calls stop at daily_budget - detail_daily_cap, so
                rider lookups always have room.
  * monthly   = the last X-RateLimit-Remaining-Month seen (decremented locally between headers).
                remaining_month <= config.reserve -> exhausted (no calls). At an IST day rollover
                one probe call is allowed so a provider-side monthly reset is noticed.
  * minute    = X-RateLimit-Remaining-Minute == 0 -> no calls until the next whole minute.
  * 429       = no calls until the next minute, and the board interval doubles (capped at
                60 min). It halves again after each RECOVER_MIN of clean responses.

State is a small JSON file written atomically after every change so a restart keeps the day's
count. It never contains the API key (the budget never sees it).
"""
from __future__ import annotations

import json
import math
import os
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from tle.core.timeutil import IST
from tle.live.contract import LiveConfig, RRResponse

Kind = Literal["board", "detail", "exceptions"]
KIND_OF_ENDPOINT: dict[str, Kind] = {"station_live": "board", "train_live": "detail",
                                     "exceptions": "exceptions"}
MAX_BOARD_MIN = 60.0     # backoff ceiling for the board interval
RECOVER_MIN = 30.0       # clean minutes before the board interval halves again
STATE_VERSION = 1


def _hhmm(s: str) -> int:
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def ist_minute(now: datetime) -> int:
    t = now.astimezone(IST)
    return t.hour * 60 + t.minute


def in_active_hours(now: datetime, config: LiveConfig) -> bool:
    """True when `now` (IST, minute resolution) is inside [active_from, active_to] inclusive."""
    m, lo, hi = ist_minute(now), _hhmm(config.active_from_ist), _hhmm(config.active_to_ist)
    return lo <= m <= hi if lo <= hi else (m >= lo or m <= hi)


def board_slot(now: datetime, interval_min: float) -> tuple[str, int]:
    """(IST day, slot index) of the board grid: slots start at IST midnight every interval."""
    t = now.astimezone(IST)
    return t.date().isoformat(), int(ist_minute(now) // max(interval_min, 1.0))


def next_board_slot(after: datetime, interval_min: float, config: LiveConfig) -> datetime:
    """First grid slot strictly after `after`'s slot that lies inside active hours (UTC)."""
    step = max(interval_min, 1.0)
    t = after.astimezone(IST)
    midnight = t.replace(hour=0, minute=0, second=0, microsecond=0)
    k = int(ist_minute(after) // step) + 1
    for _ in range(int(2 * 1440 / step) + 2):
        cand = midnight + timedelta(minutes=k * step)
        if in_active_hours(cand, config):
            return cand.astimezone(UTC)
        k += 1
    return (midnight + timedelta(days=1)).astimezone(UTC)  # unreachable for sane windows


def _iso(dt: datetime | None) -> str | None:
    return dt.astimezone(UTC).isoformat() if dt else None


def _dt(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s) if s else None


@dataclass
class _State:
    day: str = ""                       # IST date the counters belong to
    used: int = 0
    detail_used: int = 0
    errors: int = 0                     # non-2xx (incl. network) responses today
    remaining_month: int | None = None
    limit_month: int | None = None
    probe_allowed: bool = False         # one call allowed after rollover while exhausted
    wait_until: str | None = None       # ISO UTC: no calls before this (minute limit / 429)
    board_interval_min: float = 0.0     # 0 -> config.board_every_min
    interval_changed_at: str | None = None
    last_429_at: str | None = None
    last_board_at: str | None = None
    by_kind: dict[str, int] = field(default_factory=dict)


class DailyBudget:
    """Thread-safe call budget. `state_path=None` keeps state in memory only."""

    def __init__(self, config: LiveConfig, state_path: Path | None = None):
        self.config = config
        self.state_path = Path(state_path) if state_path else None
        self._lock = threading.Lock()
        self._s = self._load()

    # ---- persistence ------------------------------------------------------------------------
    def _load(self) -> _State:
        if self.state_path and self.state_path.exists():
            try:
                raw = json.loads(self.state_path.read_text(encoding="utf-8"))
                raw.pop("version", None)
                known = {k: v for k, v in raw.items() if k in _State.__dataclass_fields__}
                return _State(**known)
            except (ValueError, TypeError):
                pass  # corrupt state: start fresh rather than crash the collector
        return _State()

    def _save(self) -> None:
        if not self.state_path:
            return
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_name(self.state_path.name + ".tmp")
        body = {"version": STATE_VERSION, **self._s.__dict__}
        tmp.write_text(json.dumps(body, indent=1, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self.state_path)

    # ---- helpers ----------------------------------------------------------------------------
    def _roll(self, now: datetime) -> None:
        today = now.astimezone(IST).date().isoformat()
        if self._s.day == today:
            return
        s = self._s
        s.day, s.used, s.detail_used, s.errors, s.by_kind = today, 0, 0, 0, {}
        s.probe_allowed = self._month_exhausted()
        self._save()

    def _month_exhausted(self) -> bool:
        rm = self._s.remaining_month
        return rm is not None and rm <= self.config.reserve

    def board_interval_min(self, now: datetime | None = None) -> float:
        with self._lock:
            return self._s.board_interval_min or self.config.board_every_min

    def _interval(self) -> float:
        return self._s.board_interval_min or self.config.board_every_min

    # ---- Budget protocol --------------------------------------------------------------------
    def allow(self, kind: Kind, now: datetime) -> bool:
        with self._lock:
            self._roll(now)
            s, c = self._s, self.config
            wait = _dt(s.wait_until)
            if wait and now < wait:
                return False
            if s.used >= c.daily_budget:
                return False
            if self._month_exhausted() and not s.probe_allowed:
                return False
            if kind == "detail":
                return s.detail_used < c.detail_daily_cap
            return (s.used - s.detail_used) < max(c.daily_budget - c.detail_daily_cap, 0)

    def record(self, resp: RRResponse) -> None:
        now = resp.fetched_at
        with self._lock:
            self._roll(now)
            s = self._s
            kind = KIND_OF_ENDPOINT.get(resp.endpoint, "board")
            s.used += 1
            s.by_kind[kind] = s.by_kind.get(kind, 0) + 1
            if kind == "detail":
                s.detail_used += 1
            if kind == "board":
                s.last_board_at = _iso(now)
            s.probe_allowed = False
            ok = 200 <= resp.status < 300
            if not ok:
                s.errors += 1
            # monthly quota: trust the header, else count down locally
            q = resp.quota or {}
            if "remaining_month" in q:
                s.remaining_month = int(q["remaining_month"])
            elif s.remaining_month is not None:
                s.remaining_month = max(s.remaining_month - 1, 0)
            if "limit_month" in q:
                s.limit_month = int(q["limit_month"])
            next_min = (now.astimezone(UTC).replace(second=0, microsecond=0)
                        + timedelta(minutes=1))
            if q.get("remaining_min") == 0:
                s.wait_until = _iso(max(next_min, _dt(s.wait_until) or next_min))
            rate_limited = resp.status == 429 or (resp.error_code or "").upper() in (
                "RATE_LIMITED", "RATE_LIMIT_EXCEEDED", "TOO_MANY_REQUESTS")
            base = self.config.board_every_min
            if rate_limited:
                s.wait_until = _iso(max(next_min, _dt(s.wait_until) or next_min))
                s.board_interval_min = min(self._interval() * 2, max(MAX_BOARD_MIN, base))
                s.interval_changed_at = s.last_429_at = _iso(now)
            elif ok and self._interval() > base:
                since = _dt(s.interval_changed_at) or now
                if now - since >= timedelta(minutes=RECOVER_MIN):
                    s.board_interval_min = max(base, self._interval() / 2)
                    s.interval_changed_at = _iso(now)
            self._save()

    def status(self, now: datetime) -> dict:
        with self._lock:
            self._roll(now)
            s, c = self._s, self.config
            last_board = _dt(s.last_board_at)
            interval = self._interval()
            if last_board is not None:
                nb = next_board_slot(last_board, interval, c)
            elif in_active_hours(now, c):
                nb = now
            else:
                nb = next_board_slot(now, interval, c)
            wait = _dt(s.wait_until)
            if wait and nb < wait:
                nb = wait
            exhausted = s.used >= c.daily_budget or (self._month_exhausted() and not s.probe_allowed)
            return {
                "used_today": s.used,
                "daily_budget": c.daily_budget,
                "detail_used_today": s.detail_used,
                "remaining_month": s.remaining_month,
                "exhausted": exhausted,
                "next_board_at": None if exhausted else _iso(nb),
                # extras (not in the contract, safe for clients to ignore)
                "detail_daily_cap": c.detail_daily_cap,
                "errors_today": s.errors,
                "board_interval_min": interval,
                "wait_until": s.wait_until if wait and now < wait else None,
                "day_ist": s.day,
                "by_kind": dict(s.by_kind),
            }


def planned_day(config: LiveConfig, *, exceptions_every_min: float | None = None) -> dict:
    """Worst-case calls per IST day with this config and no backoff (for --dry-run / docs)."""
    lo, hi = _hhmm(config.active_from_ist), _hhmm(config.active_to_ist)
    span = (hi - lo + 1) if lo <= hi else (1440 - lo + hi + 1)

    def slots(step: float) -> int:
        return sum(1 for m in range(1440)
                   if m % int(step) == 0 and (lo <= m <= hi if lo <= hi else (m >= lo or m <= hi)))

    board_slots = slots(config.board_every_min)
    board = board_slots * len(config.hubs)
    exc_min = config.exceptions_every_min if exceptions_every_min is None else exceptions_every_min
    exc = math.ceil(span / exc_min) if exc_min > 0 else 0
    non_detail_cap = max(config.daily_budget - config.detail_daily_cap, 0)
    max_day = min(config.daily_budget, min(board + exc, non_detail_cap) + config.detail_daily_cap)
    return {"active_minutes": span, "board_slots": board_slots, "board_calls": board,
            "exceptions_calls": exc, "non_detail_cap": non_detail_cap,
            "detail_cap": config.detail_daily_cap, "max_calls_day": max_day,
            "max_calls_30d": max_day * 30, "max_calls_31d": max_day * 31}


__all__ = ["DailyBudget", "in_active_hours", "board_slot", "next_board_slot", "planned_day"]
