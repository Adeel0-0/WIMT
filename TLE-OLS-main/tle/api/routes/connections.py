"""/api/v1/connections — card C19 (docs/BOARD.md Phase 5 table).

POST /connections/assess      ConnectionRequest (+ `session` in the body or query) -> ConnectionView
GET  /connections/candidates  ?run_id=&station=&session=|at=                      -> Backup[]

Time: body `at` / query `at`, else the replay session clock. KeyError -> 404, ValueError -> 422.
"""
from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query

from tle.api.routes.v1 import At, Engine, Sessions, _call, _session_or_404, _utc
from tle.rider.connection import assess, candidates
from tle.rider.contract import Backup, ConnectionRequest, ConnectionView

router = APIRouter(prefix="/api/v1")


class AssessBody(ConnectionRequest):
    session: str | None = None


@router.post("/connections/assess", response_model=ConnectionView)
def assess_connection(engine: Engine, sessions: Sessions, req: AssessBody,
                      session: Annotated[str | None, Query()] = None,
                      at: Annotated[datetime | None, Query()] = None):
    when = req.at or at
    sid = req.session or session
    if when is not None:
        when = _utc(when)
    elif sid is not None:
        when = _session_or_404(sessions, sid).clock.now()
    else:
        raise HTTPException(422, "`at` is required unless a replay `session` is given")
    body = ConnectionRequest(**req.model_dump(exclude={"session"}))
    return _call(assess, engine, body, when)


@router.get("/connections/candidates", response_model=list[Backup])
def connection_candidates(engine: Engine, at: At,
                          run_id: Annotated[str, Query(min_length=1)],
                          station: Annotated[str, Query(min_length=1)]):
    return _call(candidates, engine, run_id, station.upper(), at)
