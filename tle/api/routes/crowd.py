"""Crowd reports + simulated cab/food handoff routes (card C22). Prefix /api/v1.

Time: body `at` > query `at` > query/body `session` (replay clock) > 422, like Phase 4.
Errors: unknown run/station -> 404, invalid -> 422, rate limited -> 429 (+Retry-After).
The `CrowdService` lives on `app.state.crowd` (created lazily from the app's engine), persisted
in SQLite at TLE_RIDER_DB (see routes/alerts.py::rider_db_path). Reports remember the replay
session that sent them; the SSE stream publishes `crowd.report` events on that session.
"""
from __future__ import annotations

import threading
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from tle.api.routes.alerts import rider_db_path
from tle.api.routes.v1 import Stations, _call, _session_or_404, _utc, get_engine
from tle.rider.contract import CrowdReport, CrowdReportRequest, HandoffRequest, HandoffView
from tle.rider.crowd import CrowdService, RateLimited
from tle.rider.handoff import SIG_HEADER, handoff, verify

router = APIRouter(prefix="/api/v1")
_init_lock = threading.Lock()


class CrowdReportIn(CrowdReportRequest):
    session: str | None = None


class HandoffIn(HandoffRequest):
    session: str | None = None


def get_crowd(request: Request) -> CrowdService:
    st = request.app.state
    svc = getattr(st, "crowd", None)
    if svc is None:
        with _init_lock:
            svc = getattr(st, "crowd", None)
            if svc is None:
                svc = st.crowd = CrowdService(get_engine(request), store_path=rider_db_path())
    return svc


def _resolve(request: Request, body_at: datetime | None, body_session: str | None,
             q_at: datetime | None, q_session: str | None) -> datetime:
    if body_at is not None:
        return _utc(body_at)
    if q_at is not None:
        return _utc(q_at)
    sid = body_session or q_session
    if sid is not None:
        return _session_or_404(request.app.state.sessions, sid).clock.now()
    raise HTTPException(422, "`at` is required unless a replay `session` is given")


AtQ = Annotated[datetime | None, Query(description="ISO-8601 instant (UTC if naive)")]
SessionQ = Annotated[str | None, Query(description="replay session id")]


@router.post("/crowd/reports", response_model=CrowdReport)
def post_report(request: Request, req: CrowdReportIn, at: AtQ = None, session: SessionQ = None):
    svc = get_crowd(request)
    when = _resolve(request, req.at, req.session, at, session)
    try:
        return _call(svc.submit, CrowdReportRequest(**req.model_dump(exclude={"session"})), when,
                     req.session or session)
    except RateLimited as e:
        raise HTTPException(429, str(e), headers={"Retry-After": str(e.retry_after_s)}) from e


@router.get("/crowd/reports", response_model=list[CrowdReport])
def get_reports(request: Request, stations: Stations, at: AtQ = None, session: SessionQ = None,
                window_min: Annotated[float, Query(gt=0, le=7 * 24 * 60)] = 180.0):
    svc = get_crowd(request)
    when = _resolve(request, None, None, at, session)
    return _call(svc.recent, stations, when, window_min)


@router.post("/handoff", response_model=HandoffView)
def post_handoff(request: Request, req: HandoffIn, at: AtQ = None, session: SessionQ = None):
    engine = get_engine(request)
    when = _resolve(request, req.at, req.session, at, session)
    return _call(handoff, engine, HandoffRequest(**req.model_dump(exclude={"session"})), when)


class PartnerDelivery(BaseModel):
    """The `simulated_webhook` object from POST /handoff, posted back as-is."""
    headers: dict[str, str] = {}
    body: dict[str, Any]


@router.post("/handoff/mock-partner")
def mock_partner(request: Request, delivery: PartnerDelivery):
    sig = delivery.headers.get(SIG_HEADER) or request.headers.get(SIG_HEADER)
    ok = verify(delivery.body, sig)
    return {"received": True, "verified": ok, "event": delivery.body.get("event"),
            "simulated": True, "note": "Simulated partner: nothing is booked or ordered."}
