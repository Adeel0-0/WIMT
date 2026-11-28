"""/api/v1 routes — exactly the Phase 4 table in docs/BOARD.md.

Handlers that call the engine are plain `def` so FastAPI runs them in its threadpool
(engine calls are sync and CPU-bound). Engine `KeyError` -> 404, `ValueError` -> 422.
"""
from __future__ import annotations

import csv
import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from tle.api.replay import Session, SessionManager
from tle.api.sse import event_stream
from tle.serve.contract import (
    BZA_CORRIDOR, BoardRow, CorridorStation, ExplainView, HoldRow, ReplayInfo, RunSummary,
    RunView, ServeEngine, StopForecast,
)

router = APIRouter(prefix="/api/v1")


# -- dependencies -----------------------------------------------------------------------
def get_engine(request: Request) -> ServeEngine:
    engine = getattr(request.app.state, "engine", None)
    if engine is None:
        raise HTTPException(503, "engine not loaded yet")
    return engine


def get_sessions(request: Request) -> SessionManager:
    return request.app.state.sessions


Engine = Annotated[ServeEngine, Depends(get_engine)]
Sessions = Annotated[SessionManager, Depends(get_sessions)]


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _session_or_404(sessions: SessionManager, sid: str) -> Session:
    sess = sessions.get(sid)
    if sess is None:
        raise HTTPException(404, f"unknown or expired replay session {sid!r}")
    return sess


def resolve_at(sessions: Sessions,
               at: Annotated[datetime | None, Query(description="ISO-8601 instant (UTC if naive)")] = None,
               session: Annotated[str | None, Query(description="replay session id; its clock supplies `at`")] = None,
               ) -> datetime:
    if at is not None:
        return _utc(at)
    if session is not None:
        return _session_or_404(sessions, session).clock.now()
    raise HTTPException(422, "`at` is required unless a replay `session` is given")


At = Annotated[datetime, Depends(resolve_at)]


def parse_stations(stations: Annotated[str | None, Query(description="comma-separated station codes")] = None
                   ) -> list[str]:
    if stations is None or not stations.strip():
        return list(BZA_CORRIDOR)
    codes = [s.strip().upper() for s in stations.split(",") if s.strip()]
    if not codes:
        raise HTTPException(422, "stations must list at least one code")
    return codes


Stations = Annotated[list[str], Depends(parse_stations)]


def _call(fn, *args, **kw):
    try:
        return fn(*args, **kw)
    except KeyError as e:
        raise HTTPException(404, str(e.args[0]) if e.args else "not found") from e
    except ValueError as e:
        raise HTTPException(422, str(e)) from e


# -- engine routes ----------------------------------------------------------------------
@router.get("/replay/info", response_model=ReplayInfo)
def replay_info(engine: Engine):
    return engine.replay_info()


@router.get("/corridor", response_model=list[CorridorStation])
def corridor(engine: Engine, stations: Stations):
    return _call(engine.corridor, stations)


@router.get("/corridor/runs", response_model=list[RunSummary])
def corridor_runs(engine: Engine, stations: Stations, at: At):
    return _call(engine.corridor_runs, stations, at)


class FoundRun(BaseModel):
    run_id: str


@router.get("/runs/find", response_model=FoundRun)
def find_run(engine: Engine, train_no: Annotated[str, Query(min_length=1)],
             date_: Annotated[date, Query(alias="date")]):
    run_id = _call(engine.find_run, train_no, date_)
    if run_id is None:
        raise HTTPException(404, f"no run for train {train_no} on {date_}")
    return FoundRun(run_id=run_id)


@router.get("/runs/{run_id}", response_model=RunView)
def run_view(engine: Engine, run_id: str, at: At):
    return _call(engine.run_view, run_id, at)


@router.get("/runs/{run_id}/stops/{seq}/history", response_model=list[StopForecast])
def stop_history(engine: Engine, run_id: str, seq: int, at: At):
    return _call(engine.stop_history, run_id, seq, at)


@router.get("/stations/{code}/board", response_model=list[BoardRow])
def station_board(engine: Engine, code: str, at: At,
                  window: Annotated[int, Query(ge=1, le=24 * 60)] = 120):
    return _call(engine.station_board, code.upper(), at, window)


@router.get("/forecasts/{fc_id}/explain", response_model=ExplainView)
def explain(engine: Engine, fc_id: str):
    return _call(engine.explain, fc_id)


class HoldRequest(BaseModel):
    stations: list[str] = Field(default_factory=lambda: list(BZA_CORRIDOR))
    at: datetime
    run_id: str
    station: str
    minutes: float = Field(ge=0, le=24 * 60)


@router.post("/scenarios/hold", response_model=list[HoldRow])
def hold(engine: Engine, req: HoldRequest):
    return _call(engine.hold, req.stations or list(BZA_CORRIDOR), _utc(req.at), req.run_id,
                 req.station.upper(), req.minutes)


# -- scoreboard ---------------------------------------------------------------------------
def _num(v: str):
    try:
        f = float(v)
    except ValueError:
        return v
    return int(f) if f.is_integer() and "." not in v else f


SCOREBOARD_FILES = ("scoreboard_current.json", "scoreboard_v2.json")   # current champion first


@router.get("/scoreboard")
def scoreboard(request: Request):
    reports: Path = request.app.state.reports_dir
    sb = next((reports / n for n in SCOREBOARD_FILES if (reports / n).exists()), None)
    if sb is None:
        raise HTTPException(404, f"{' / '.join(SCOREBOARD_FILES)} not found")
    lag = reports / "lag_stress_v2.csv"
    out = json.loads(sb.read_text(encoding="utf-8"))
    out["source_file"] = sb.name
    rows = []
    if lag.exists():
        with lag.open(newline="", encoding="utf-8") as f:
            rows = [{k: _num(v) for k, v in r.items()} for r in csv.DictReader(f)]
    out["lag_stress"] = rows
    live = reports / "live" / "summary.json"          # C38 live scoring (null until a live day)
    try:
        out["live"] = json.loads(live.read_text(encoding="utf-8")) if live.exists() else None
    except (OSError, ValueError):
        out["live"] = None
    return out


# -- replay sessions ----------------------------------------------------------------------
class SessionCreate(BaseModel):
    start: datetime | None = None
    speed: float = Field(60.0, gt=0, le=10_000)
    paused: bool = False


class SessionPatch(BaseModel):
    at: datetime | None = None
    speed: float | None = Field(None, gt=0, le=10_000)
    paused: bool | None = None


class SessionInfo(BaseModel):
    session_id: str
    at: datetime
    speed: float
    paused: bool


@router.post("/replay/sessions", response_model=SessionInfo, status_code=201)
def create_session(engine: Engine, sessions: Sessions,
                   req: Annotated[SessionCreate | None, Body()] = None):
    req = req or SessionCreate()
    start = _utc(req.start) if req.start else engine.replay_info().default_start
    return sessions.create(start, req.speed, req.paused).info()


@router.get("/replay/sessions/{sid}", response_model=SessionInfo)
def get_session(sessions: Sessions, sid: str):
    return _session_or_404(sessions, sid).info()


@router.patch("/replay/sessions/{sid}", response_model=SessionInfo)
def patch_session(sessions: Sessions, sid: str, req: SessionPatch):
    sess = _session_or_404(sessions, sid)
    return sessions.update(sess, at=_utc(req.at) if req.at else None, speed=req.speed,
                           paused=req.paused).info()


# -- SSE ----------------------------------------------------------------------------------
@router.get("/stream")
async def stream(request: Request, sessions: Sessions, stations: Stations,
                 session: Annotated[str, Query()],
                 last_event_id: Annotated[str | None, Header()] = None,
                 last_id_q: Annotated[int | None, Query(alias="lastEventId", ge=0)] = None,
                 max_ticks: Annotated[int | None, Query(ge=1, include_in_schema=False)] = None):
    engine = get_engine(request)
    sess = _session_or_404(sessions, session)
    _call(engine.corridor, stations)       # validate stations up front (422 before streaming)
    last: int | None = last_id_q
    if last_event_id:
        try:
            last = int(last_event_id)
        except ValueError as e:
            raise HTTPException(422, "Last-Event-ID must be an integer") from e
    st = request.app.state
    gen = event_stream(request, sess, stations, last, tick_s=st.tick_s,
                       heartbeat_s=st.heartbeat_s, max_ticks=max_ticks)
    return StreamingResponse(gen, media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
