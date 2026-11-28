"""Phase 8 live-mode contract (integrator-owned; cards C34–C38 import, never edit).

Plan: docs/live-mode-plan.md. Data source: RailRadar REST API (https://api.railradar.in).

Data flow
    RailRadarClient (HTTP, quota headers)  ->  adapter (pure: JSON -> EventBatch)
      -> lake (source = SOURCE, same canonical tables as pjay)  ->  LiveEngine (WallClock)
      -> forecasts -> ledger -> API/SSE -> web "LIVE"
    Next morning: pjay-in NTES actuals score yesterday's live ledger (tle/ops/live_score.py).

Point-in-time rule for live data: an observation is usable at `at` iff
    max(occurred_at + LAG, available_at) <= at
`available_at` = RailRadar `lastUpdatedAt` of the response that first contained the event
(never earlier than occurred_at), `ingested_at` = our fetch time.

Evidence rule: only events RailRadar marks as observed count as `reported = True`
(route stop `provenance == "observed"` with an `actualDeparture`/`actualArrival`, or a
station-board row with live.type in {"departed", "at-station"}). Everything else (expected
times, provider ETAs, inferred positions) is NOT evidence and is never written as reported.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Literal, Protocol

SOURCE = "railradar_live"
BASE_URL = "https://api.railradar.in"
RAW_DIR = "data/raw/railradar"          # private raw JSON, one file per call (gitignored)

# ---- configuration (env) ------------------------------------------------------------------
ENV_KEY = "RAILRADAR_API_KEY"           # never logged, never written to disk or the lake


@dataclass(frozen=True)
class LiveConfig:
    hubs: tuple[str, ...] = ("BZA", "EE", "TEL", "OGL")   # station boards polled for coverage
    board_every_min: float = 10.0                         # board sweep interval
    board_hours: int = 4                                  # RailRadar allows 2/4/6/8
    active_from_ist: str = "05:00"                        # no board sweeps outside this window
    active_to_ist: str = "23:59"
    daily_budget: int = 900                               # hard cap on calls per IST day
    detail_ttl_s: float = 180.0                           # cache for on-demand train detail
    detail_daily_cap: int = 400                           # part of daily_budget for rider lookups
    reserve: int = 50                                     # never spend the last N monthly calls
    exceptions_every_min: float = 60.0                    # 0 disables the separate exceptions poll

    @classmethod
    def from_env(cls) -> LiveConfig:
        e = os.environ
        hubs = tuple(s.strip().upper() for s in e.get("TLE_LIVE_HUBS", "").split(",") if s.strip())
        return cls(
            hubs=hubs or cls.hubs,
            board_every_min=float(e.get("TLE_LIVE_BOARD_MIN", cls.board_every_min)),
            exceptions_every_min=float(e.get("TLE_LIVE_EXCEPTIONS_MIN", cls.exceptions_every_min)),
            daily_budget=int(e.get("TLE_LIVE_DAILY_BUDGET", cls.daily_budget)),
            detail_ttl_s=float(e.get("TLE_LIVE_DETAIL_TTL_S", cls.detail_ttl_s)),
            detail_daily_cap=int(e.get("TLE_LIVE_DETAIL_CAP", cls.detail_daily_cap)),
            reserve=max(0, int(e.get("TLE_LIVE_MONTHLY_RESERVE", cls.reserve))),
        )


# ---- HTTP client (C34) ----------------------------------------------------------------------
@dataclass
class RRResponse:
    """One API call. `payload` is the parsed JSON body (None on transport failure)."""
    endpoint: Literal["train_live", "station_live", "exceptions"]
    key: str                              # train number or station code ("" for exceptions)
    status: int                           # HTTP status; 0 = network error
    payload: dict | None
    fetched_at: datetime                  # UTC, when we received it
    quota: dict[str, int] = field(default_factory=dict)  # parsed X-RateLimit-* headers:
    #   {"limit_month", "remaining_month", "limit_min", "remaining_min"} (missing -> absent)
    error_code: str | None = None         # payload["error"]["code"] when success is false


class RailRadarClient(Protocol):
    def train_live(self, number: str, start_date: date | None = None) -> RRResponse: ...
    def station_live(self, code: str, hours: int = 4) -> RRResponse: ...
    def exceptions(self) -> RRResponse: ...


# ---- adapter (C34): pure functions, JSON -> tle.ingest.base.EventBatch ------------------------
# parse_train_live(payload: dict, *, fetched_at: datetime) -> EventBatch
#     schedule_rev (full route), observation (reported only per evidence rule; also a POS row
#     for currentLocation with reported=False), exception (cancelled/diverted from `exceptions`).
# parse_station_live(payload: dict, *, fetched_at: datetime) -> EventBatch
#     one ARR/DEP observation per row with live.type in {"at-station","departed"};
#     occurred_at = departedAt / actual time if given, else scheduled + delayMinutes (quality 0.5);
#     cancelled rows -> exception. Also returns the (train_no, start_date) pairs seen, via
#     `boards_seen(payload) -> list[tuple[str, date]]`.
# All batches: source=SOURCE, availability="measured", run_id = tle.core.ids.run_id(train, startDate).


# ---- budget + collector (C35) ----------------------------------------------------------------
class Budget(Protocol):
    def allow(self, kind: Literal["board", "detail", "exceptions"], now: datetime) -> bool: ...
    def record(self, resp: RRResponse) -> None: ...
    def status(self, now: datetime) -> dict: ...   # see BudgetStatus keys below


# BudgetStatus dict keys: used_today, daily_budget, detail_used_today, remaining_month (int|None),
# exhausted (bool), next_board_at (ISO str|None).


# ---- serving (C36) ---------------------------------------------------------------------------
Mode = Literal["live", "replay"]
# GET  /api/v1/mode -> {"mode": Mode, "source": str, "now": ISO, "key_configured": bool,
#                       "budget": BudgetStatus|None, "replay_url": str|None, "live_url": str|None,
#                       "calibration_note": str|None}
# POST /api/v1/live/fetch {"train_no": str} -> {"run_id": str|None, "fetched": bool,
#                       "reason": "ok"|"cached"|"budget"|"no_key"|"not_found"|"not_running"|"error"}
# In live mode: ReplayInfo.first_day = yesterday (IST), last_day = today (IST); replay sessions
# are created with a WallClock (speed 1, seek/pause rejected with 409).
CALIBRATION_NOTE = ("Live calibration in progress: the model learned from NTES station reports; "
                    "live data comes from RailRadar. Windows are being checked against next-day NTES times.")

__all__ = ["SOURCE", "BASE_URL", "RAW_DIR", "ENV_KEY", "LiveConfig", "RRResponse",
           "RailRadarClient", "Budget", "Mode", "CALIBRATION_NOTE"]
