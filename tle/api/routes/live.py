"""Live-mode routes (card C36, contract tle/live/contract.py).

    GET  /api/v1/mode        -> {"mode", "source", "now", "key_configured", "budget",
                                 "replay_url", "calibration_note", "live_url"}
    POST /api/v1/live/fetch  {"train_no"} -> {"run_id", "fetched", "reason"}

`/live/fetch` never calls RailRadar itself: it asks the in-process collector
(`app.state.collector`, started only with TLE_LIVE_COLLECT=1) and otherwise answers
"no_key" (no RAILRADAR_API_KEY) or "error" (key set but no collector running).
The API key is never returned; only whether one is configured.
"""
from __future__ import annotations

import logging
import os
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from tle.core.timeutil import IST
from tle.live.contract import CALIBRATION_NOTE, ENV_KEY

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1")

Reason = Literal["ok", "cached", "budget", "no_key", "not_found", "not_running", "error"]
REASONS = {"ok", "cached", "budget", "no_key", "not_found", "not_running", "error"}


class ModeInfo(BaseModel):
    mode: Literal["live", "replay"]
    source: str
    now: datetime
    key_configured: bool
    budget: dict | None = None
    replay_url: str | None = None
    calibration_note: str | None = None
    live_url: str | None = None     # set by the /replay app of TLE_ENGINE=live+lake: link back to live


class FetchRequest(BaseModel):
    train_no: str = Field(min_length=1, max_length=8)


class FetchResult(BaseModel):
    run_id: str | None = None
    fetched: bool = False
    reason: Reason


def engine_mode(engine) -> str:
    return "live" if getattr(engine, "mode", "replay") == "live" else "replay"


def _engine(request: Request):
    engine = getattr(request.app.state, "engine", None)
    if engine is None:
        raise HTTPException(503, "engine not loaded yet")
    return engine


def _now(engine) -> datetime:
    fn = getattr(engine, "now", None)
    if engine_mode(engine) == "live" and callable(fn):
        return fn()
    return datetime.now(UTC)


def _budget_status(collector, now: datetime) -> dict | None:
    """BudgetStatus from the collector (C35) if it exposes one; never raises."""
    if collector is None:
        return None
    try:
        budget = getattr(collector, "budget", None)
        if budget is not None and callable(getattr(budget, "status", None)):
            return dict(budget.status(now))
        fn = getattr(collector, "budget_status", None)
        if callable(fn):
            return dict(fn(now))
    except Exception:  # noqa: BLE001
        log.warning("collector budget status failed", exc_info=True)
    return None


def _field(res: Any, name: str, default=None):
    if isinstance(res, dict):
        return res.get(name, default)
    return getattr(res, name, default)


@router.get("/mode", response_model=ModeInfo)
def mode(request: Request):
    engine = _engine(request)
    live = engine_mode(engine) == "live"
    now = _now(engine)
    collector = getattr(request.app.state, "collector", None)
    return ModeInfo(
        mode="live" if live else "replay",
        source=str(getattr(engine, "source", None) or getattr(engine, "name", None) or type(engine).__name__),
        now=now,
        key_configured=bool(os.environ.get(ENV_KEY)),
        budget=_budget_status(collector, now) if live else None,
        # TLE_REPLAY_URL wins; with TLE_ENGINE=live+lake the parent app sets "/replay/".
        replay_url=os.environ.get("TLE_REPLAY_URL") or getattr(request.app.state, "replay_url", None),
        calibration_note=CALIBRATION_NOTE if live else None,
        live_url=None if live else getattr(request.app.state, "live_url", None),
    )


@router.post("/live/fetch", response_model=FetchResult)
def live_fetch(request: Request, req: FetchRequest):
    engine = _engine(request)
    train_no = req.train_no.strip()
    collector = getattr(request.app.state, "collector", None)
    fetch = getattr(collector, "fetch_train", None) if collector is not None else None
    if not callable(fetch):
        return FetchResult(reason="error" if os.environ.get(ENV_KEY) else "no_key")
    try:
        res = fetch(train_no)
    except Exception:  # noqa: BLE001 — never 500 to riders
        log.warning("collector fetch_train(%s) failed", train_no, exc_info=True)
        return FetchResult(reason="error")
    reason = str(_field(res, "reason", "ok") or "ok")
    if reason not in REASONS:
        reason = "error"
    fetched = bool(_field(res, "fetched", reason == "ok"))
    run_id = _field(res, "run_id")
    if fetched:   # make the new observations visible right away instead of at the next tick
        refresh = getattr(engine, "refresh", None)
        if callable(refresh):
            try:
                refresh()
            except Exception:  # noqa: BLE001
                log.warning("engine refresh after fetch failed", exc_info=True)
    if run_id is None and reason in ("ok", "cached"):
        try:
            find = getattr(engine, "find_run", None)
            now = _now(engine)
            run_id = find(train_no, now.astimezone(IST).date()) if callable(find) else None
        except Exception:  # noqa: BLE001
            run_id = None
    return FetchResult(run_id=str(run_id) if run_id else None, fetched=fetched, reason=reason)


__all__ = ["router", "ModeInfo", "FetchRequest", "FetchResult", "engine_mode"]
