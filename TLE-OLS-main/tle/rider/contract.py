"""Phase 5 contract: rider services (design §11). Shapes shared by tle/rider/*, the API
routers (tle/api/routes/{connections,alerts,chat,crowd}.py) and the web app.

Ground rules from the research brief (binding):
- Connection: success means D_out - A_in - W >= 0 with both trains serving the station.
  Two independent 80% windows do NOT give an 80% connection probability. A probability is
  shown only when it comes from paired history (same station, same two trains, past days),
  with its count. Otherwise show margins + a label.
- Platforms are shown only with their source; never invented.
- Alerts: opt-in, deduplicated, expire with the run, one-tap unsubscribe; leave-by advice uses
  the EARLY departure bound and is suppressed when data is STALE/DARK.
- Chat: the assistant may only state what tools returned (times, windows, freshness, source).
- Crowd reports never become ground-truth labels; they're shown as unverified until corroborated.
- Cab/food handoff is a prefilled link or a SIMULATED partner webhook, labelled as such.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from tle.serve.contract import StopForecast, Tier

# ------------------------------------------------------------------ connections
ConnLabel = Literal["comfortable", "tight", "at_risk", "missed", "unknown"]


class ConnectionRequest(BaseModel):
    inbound_run_id: str
    outbound_run_id: str
    station: str
    walk_min: float = 10.0          # walking + boarding buffer chosen by the rider
    at: datetime | None = None      # replay time; defaults to the session clock


class Backup(BaseModel):
    run_id: str
    train_no: str
    sched_dep: datetime
    reaches: list[str] = Field(default_factory=list)   # next few stations it calls at
    note: str = "From the timetable; check seat availability with IRCTC/NTES."


class ConnectionView(BaseModel):
    station: str
    walk_min: float
    inbound: StopForecast | None            # inbound arrival forecast at `station`
    outbound_dep_lo: datetime | None        # outbound departure window at `station`
    outbound_dep_hi: datetime | None
    outbound_sched_dep: datetime | None
    margin_worst_min: float | None          # out_lo - in_hi - walk
    margin_best_min: float | None           # out_hi - in_lo - walk
    label: ConnLabel
    basis: Literal["margins", "paired_history"]
    paired_success_rate: float | None = None  # only with basis="paired_history"
    paired_n: int | None = None
    tier: Tier                              # worst freshness of the two trains
    backups: list[Backup] = Field(default_factory=list)
    explanation: str = ""


# ------------------------------------------------------------------ alerts
AlertKind = Literal["eta_change", "connection_risk", "leave_by"]


class SubscriptionRequest(BaseModel):
    run_id: str
    station: str
    kind: AlertKind = "eta_change"
    threshold_min: float = 10.0             # ETA shift that matters to this rider
    channel: Literal["in_app", "telegram"] = "in_app"
    telegram_chat_id: str | None = None     # only for channel=telegram (opt-in via the bot)
    travel_to_station_min: float | None = None   # for leave_by
    outbound_run_id: str | None = None      # for connection_risk
    walk_min: float = 10.0
    session: str | None = None              # replay session the subscription lives in


class Subscription(SubscriptionRequest):
    sub_id: str
    created_at: datetime
    expires_at: datetime                    # end of the run (+ 1 h)
    state: Literal["idle", "pending", "cooldown", "expired"] = "idle"
    last_sent_eta: datetime | None = None


class AlertEvent(BaseModel):
    alert_id: str
    sub_id: str
    at: datetime                            # (replay) time it fired
    kind: AlertKind
    title: str
    body: str                               # plain rider language, IST times
    run_id: str
    station: str
    channel: str
    delivered: bool
    unsubscribe_url: str


# ------------------------------------------------------------------ chat
class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class ChatRequest(BaseModel):
    messages: list[ChatMessage]
    session: str | None = None              # replay session: "now" for the assistant
    at: datetime | None = None


class ToolCall(BaseModel):
    name: str
    input: dict
    output_summary: str


class ChatResponse(BaseModel):
    reply: str
    tool_calls: list[ToolCall] = Field(default_factory=list)
    model: str
    as_of: datetime


# ------------------------------------------------------------------ crowd + handoff
class CrowdReportRequest(BaseModel):
    run_id: str
    kind: Literal["stopped", "moving_slowly", "crowded", "other"] = "stopped"
    near_station: str
    note: str | None = Field(default=None, max_length=140)
    reporter: str                           # opaque client id; hashed server-side
    at: datetime | None = None


class CrowdReport(BaseModel):
    report_id: str
    run_id: str
    kind: str
    near_station: str
    reported_at: datetime
    status: Literal["unverified", "corroborated", "rejected"]
    reason: str | None = None               # why rejected / how corroborated
    n_reporters: int = 1


class HandoffRequest(BaseModel):
    run_id: str
    station: str
    kind: Literal["cab", "food"]
    at: datetime | None = None


class HandoffView(BaseModel):
    kind: Literal["cab", "food"]
    station: str
    suggested_time: datetime                # cab pickup / food delivery time
    window: tuple[datetime, datetime] | None
    deep_link: str | None                   # prefilled link the rider opens themself
    simulated_webhook: dict | None          # what a partner integration WOULD receive
    simulated: bool = True
    note: str
