"""Phase 4 contract: what the serving engine returns and the API/web consume (design §10–§12).

Engine (tle/serve, card C15) implements `ServeEngine`. API (tle/api, C16) exposes it over
REST + SSE and is tested against `tle.serve.fake.FakeEngine`. Web (web/, C17) renders these
JSON shapes. All instants are ISO-8601 UTC strings; the web renders IST.

Freshness ladder (v2 model was trained/calibrated on evidence up to 60 min old):
  FRESH  age <= 15 min   model ETA + calibrated window
  AGING  age <= 45 min   model ETA + (wider) calibrated window
  STALE  age <= 60 min   model ETA + widest window, "last seen at X"
  DARK   age  > 60 min   no ETA: schedule + last verified event only
  EXCEPTION              cancelled / diverted run: no ETA
Overdue: a stop whose predicted arrival has passed without a reported arrival. What the ETA
does then is decided by `tle.serve.policy.overdue_policy` (the user's call).
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Literal, Protocol

from pydantic import BaseModel, Field

Tier = Literal["FRESH", "AGING", "STALE", "DARK", "EXCEPTION"]
FRESH_MAX_MIN, AGING_MAX_MIN, STALE_MAX_MIN = 15.0, 45.0, 60.0
MODEL_NAME = "lgbm_q_v2"

# Default demo corridor: Vijayawada (BZA) and neighbours, ordered north→south (C11 walk).
BZA_CORRIDOR = ["NDD", "TDD", "EE", "BZA", "TEL", "BPP", "CLX", "OGL"]


def tier_for_age(age_min: float | None) -> Tier:
    if age_min is None or age_min > STALE_MAX_MIN:
        return "DARK"
    if age_min <= FRESH_MAX_MIN:
        return "FRESH"
    return "AGING" if age_min <= AGING_MAX_MIN else "STALE"


class Evidence(BaseModel):
    event: Literal["ARR", "DEP"]
    station: str
    seq: int
    at: datetime                     # occurred_at of the last usable reported event
    age_min: float                   # as_of - at
    delay_min: float
    source: str = "pjay_live"
    reported: bool = True


class Window(BaseModel):
    lo: datetime
    hi: datetime
    nominal: float = 0.8


class StopForecast(BaseModel):
    fc_id: str                       # stable: f"{run_id}|{seq}|{issued_at epoch ms}"
    issued_at: datetime
    tier: Tier
    eta: datetime | None             # None when DARK / EXCEPTION
    window: Window | None
    carry_forward: datetime | None   # sched_arr + d_last
    model: str = MODEL_NAME
    overdue: bool = False            # predicted arrival passed, no arrival reported yet
    reasons: list[str] = Field(default_factory=list)   # short evidence-based strings


class StopView(BaseModel):
    seq: int
    station: str
    sched_arr: datetime | None
    sched_dep: datetime | None
    actual_arr: datetime | None = None   # only if reported and usable by as_of
    actual_dep: datetime | None = None
    status: Literal["passed", "next", "upcoming"]
    forecast: StopForecast | None = None


class RunView(BaseModel):
    run_id: str
    train_no: str
    train_name: str | None = None
    category: str | None = None
    service_date: date
    as_of: datetime
    status: Literal["not_started", "running", "completed", "cancelled", "diverted"]
    tier: Tier
    evidence: Evidence | None
    stops: list[StopView]


class RunSummary(BaseModel):
    """One dot on the corridor twin."""
    run_id: str
    train_no: str
    category: str | None = None
    direction: Literal["up", "down"]        # along the corridor list order (down = index increasing)
    from_station: str                        # last passed corridor station (or last evidence station)
    to_station: str | None                   # next corridor station
    position: float                          # corridor offset in schematic minutes (see CorridorStation)
    position_inferred: bool = True           # interpolated between reports, not measured GPS
    delay_min: float | None
    tier: Tier
    next_eta: datetime | None = None


class CorridorStation(BaseModel):
    station: str
    offset_min: float                        # cumulative median scheduled running minutes from the first station
    is_junction: bool = False


class GeoStation(BaseModel):
    """A station with coordinates (datameet stations.json, CC0, ~2016 vintage)."""
    station: str
    name: str | None = None
    lat: float
    lon: float
    source: str = "datameet"


class GeoRun(RunSummary):
    """A corridor run placed on the map: linear interpolation between the coordinates of
    `from_station` and `to_station` using the same fraction as the schematic position."""
    lat: float
    lon: float
    bearing_deg: float | None = None


class BoardRow(BaseModel):
    run_id: str
    train_no: str
    category: str | None = None
    sched_arr: datetime | None
    actual_arr: datetime | None = None
    forecast: StopForecast | None = None


class Contribution(BaseModel):
    feature: str
    value: float | str | None
    minutes: float                           # SHAP contribution to the median residual (min)


class ExplainView(BaseModel):
    fc_id: str
    run_id: str
    seq: int
    changed: list[str]                       # evidence changes since the previous forecast
    contributions: list[Contribution]        # top model contributions (LightGBM pred_contrib)
    note: str = ("Contributions explain the model's estimate; they are not confirmed causes. "
                 "A cause attributed to a named train needs an operations record.")


class HoldRow(BaseModel):
    run_id: str
    station: str
    event: Literal["ARR", "DEP"]
    eta_base: datetime
    eta: datetime
    delta_min: float
    binding_constraint: str
    binding_run_id: str | None
    hypothetical: bool = True


class ReplayInfo(BaseModel):
    first_day: date
    last_day: date
    default_start: datetime
    corridor: list[CorridorStation]


# SSE event envelope (event name = `type`)
class StreamEvent(BaseModel):
    type: Literal["clock", "forecast.revised", "observation.received", "freshness.changed", "run.status",
                  "alert", "crowd.report"]
    at: datetime                              # simulated (replay) or wall time
    run_id: str | None = None
    payload: dict = Field(default_factory=dict)


class ServeEngine(Protocol):
    def replay_info(self) -> ReplayInfo: ...
    def corridor(self, stations: list[str]) -> list[CorridorStation]: ...
    def corridor_runs(self, stations: list[str], at: datetime) -> list[RunSummary]: ...
    def find_run(self, train_no: str, service_date: date) -> str | None: ...
    def run_view(self, run_id: str, at: datetime) -> RunView: ...
    def stop_history(self, run_id: str, seq: int, at: datetime) -> list[StopForecast]: ...
    def station_board(self, station: str, at: datetime, window_min: int = 120) -> list[BoardRow]: ...
    def explain(self, fc_id: str) -> ExplainView: ...
    def hold(self, stations: list[str], at: datetime, run_id: str, station: str,
             minutes: float) -> list[HoldRow]: ...
