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

This module emits nothing to SSE; an integrator may publish `crowd.report` events later.
"""
from __future__ import annotations

import hashlib
import hmac
import math
import os
import secrets
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from tle.rider.contract import CrowdReport, CrowdReportRequest
from tle.serve.contract import RunView, ServeEngine

LOOKAHEAD_STOPS = 3
RATE_LIMIT_MIN = 5.0
DEDUPE_MIN = 15.0
CORROBORATE_MIN = 15.0
RETENTION_DAYS = 7
RECENT_MIN = 180.0          # default look-back for the map overlay
OFFICIAL_KINDS = {"stopped", "moving_slowly"}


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

    def view(self) -> CrowdReport:
        return CrowdReport(report_id=self.report_id, run_id=self.run_id, kind=self.kind,
                           near_station=self.near_station, reported_at=self.reported_at,
                           status=self.status, reason=self.reason, n_reporters=self.n_reporters)


class CrowdService:
    def __init__(self, engine: ServeEngine, salt: str | bytes | None = None):
        self.engine = engine
        salt = salt if salt is not None else os.environ.get("TLE_SALT") or secrets.token_hex(16)
        self._salt = salt.encode() if isinstance(salt, str) else salt
        self._recs: list[_Rec] = []
        self._lock = threading.Lock()

    # -- privacy ------------------------------------------------------------------------
    def hash_reporter(self, reporter: str) -> str:
        return hmac.new(self._salt, reporter.encode(), hashlib.sha256).hexdigest()[:32]

    # -- retention ----------------------------------------------------------------------
    def purge(self, at: datetime) -> int:
        cutoff = _utc(at) - timedelta(days=RETENTION_DAYS)
        with self._lock:
            before = len(self._recs)
            self._recs = [r for r in self._recs if r.reported_at >= cutoff]
            return before - len(self._recs)

    # -- submit -------------------------------------------------------------------------
    def submit(self, req: CrowdReportRequest, at: datetime) -> CrowdReport:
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
                       route_idx=idx, reported_at=at, reporter_hash=h, note=req.note)
            if req.kind in OFFICIAL_KINDS:
                self._set_target(rec, rv, idx)
            self._recs.append(rec)
            self._corroborate_crowd(rec)
            return rec.view()

    @staticmethod
    def _set_target(rec: _Rec, rv: RunView, idx: int) -> None:
        for s in rv.stops[idx:]:
            if s.status != "passed":
                if s.forecast is not None and s.forecast.window is not None:
                    rec.target_station, rec.target_hi = s.station, s.forecast.window.hi
                return

    def _corroborate_crowd(self, new: _Rec) -> None:
        """Rule 1 (caller holds the lock)."""
        peers = [r for r in self._recs
                 if r.run_id == new.run_id and r.kind == new.kind
                 and abs(r.route_idx - new.route_idx) <= 1
                 and abs((r.reported_at - new.reported_at).total_seconds()) <= CORROBORATE_MIN * 60]
        hashes = {r.reporter_hash for r in peers}
        if len(hashes) < 2:
            return
        for r in peers:
            r.cluster |= hashes
        n = len(set().union(*(r.cluster for r in peers)))
        for r in peers:
            r.status, r.n_reporters = "corroborated", max(r.n_reporters, n)
            if not (r.reason or "").startswith("confirmed by official"):
                r.reason = (f"corroborated by {r.n_reporters} independent reporters within "
                            f"{CORROBORATE_MIN:.0f} min at the same or adjacent stations")

    def _corroborate_official(self, at: datetime) -> None:
        """Rule 2: check pending targets against official observations visible at `at`."""
        with self._lock:
            pending = [r for r in self._recs if r.status == "unverified" and r.target_hi
                       and r.reported_at <= at]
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
            else:
                with self._lock:
                    r.target_hi = None      # arrived on time: stays unverified, stop checking
                    r.reason = (f"official arrival at {r.target_station} was within the "
                                "forecast window; not confirmed")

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
