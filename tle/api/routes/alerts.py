"""/api/v1/alerts — rider alert subscriptions (card C20, Phase 5 table in docs/BOARD.md).

The `AlertService` lives on `app.state.alerts`, created lazily on first use with the app's
engine. Persistence (C30): SQLite at env TLE_RIDER_DB (default data/rider.db; shared with
crowd reports; legacy TLE_ALERTS_DB still honoured). TLE_RIDER_DB="" or ":memory:" keeps
everything in memory, which is also the default under pytest. Telegram stays disabled unless TELEGRAM_BOT_TOKEN and TLE_TELEGRAM_SEND=1 are set.
The SSE stream (tle/api/sse.py) calls `evaluate` each tick for sessions with subscriptions.
"""
from __future__ import annotations

import html
import os
import threading
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse

from tle.api.routes.v1 import Sessions, _session_or_404, _utc, get_engine
from tle.rider.alerts import AlertService
from tle.rider.channels import telegram_from_env
from tle.rider.contract import AlertEvent, Subscription, SubscriptionRequest

router = APIRouter(prefix="/api/v1", tags=["alerts"])
_init_lock = threading.Lock()


DEFAULT_RIDER_DB = "data/rider.db"


def rider_db_path() -> str | None:
    """SQLite file for rider state (alerts + crowd), or None for in-memory.

    TLE_RIDER_DB wins (empty or ":memory:" = in-memory), then the legacy TLE_ALERTS_DB, then
    data/rider.db, except under pytest (PYTEST_CURRENT_TEST set) where the default is in-memory
    so test runs never share state through a file."""
    v = os.environ.get("TLE_RIDER_DB")
    if v is None:
        v = os.environ.get("TLE_ALERTS_DB")
    if v is None:
        v = None if "PYTEST_CURRENT_TEST" in os.environ else DEFAULT_RIDER_DB
    return None if not v or v == ":memory:" else v


def alert_service(request: Request) -> AlertService:
    st = request.app.state
    svc = getattr(st, "alerts", None)
    if svc is None:
        with _init_lock:
            svc = getattr(st, "alerts", None)
            if svc is None:
                svc = AlertService(get_engine(request), store_path=rider_db_path(),
                                   channels={"telegram": telegram_from_env()})
                st.alerts = svc
    return svc


@router.post("/alerts/subscriptions", response_model=Subscription, status_code=201)
def create_subscription(request: Request, sessions: Sessions, req: SubscriptionRequest,
                        at: Annotated[datetime | None, Query()] = None):
    svc = alert_service(request)
    if req.session:
        now = _session_or_404(sessions, req.session).clock.now()
    else:
        now = _utc(at) if at else datetime.now(UTC)
    try:
        return svc.subscribe(req, now)
    except KeyError as e:
        raise HTTPException(404, str(e).strip("'\"")) from e
    except ValueError as e:
        raise HTTPException(422, str(e)) from e


@router.get("/alerts/subscriptions", response_model=list[Subscription])
def list_subscriptions(request: Request, session: Annotated[str | None, Query()] = None):
    return alert_service(request).list(session)


@router.delete("/alerts/subscriptions/{sub_id}", status_code=204)
def delete_subscription(request: Request, sub_id: str):
    if not alert_service(request).unsubscribe(sub_id):
        raise HTTPException(404, f"unknown subscription {sub_id!r}")
    return Response(status_code=204)


_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Alerts stopped</title>
<style>body{{font:16px/1.5 system-ui,sans-serif;max-width:32rem;margin:3rem auto;padding:0 1rem;
color:#1b1b1b;background:#fff}}@media (prefers-color-scheme:dark){{body{{color:#eee;background:#111}}}}</style>
</head><body><h1>{title}</h1><p>{text}</p></body></html>"""


@router.get("/alerts/unsubscribe/{token}", response_class=HTMLResponse)
def unsubscribe(request: Request, token: str):
    sub = alert_service(request).unsubscribe_token(token)
    if sub is None:
        return HTMLResponse(_PAGE.format(title="Nothing to stop",
                                         text="This alert link has already been used or has expired."),
                            status_code=404)
    text = (f"You will get no more {html.escape(sub.kind.replace('_', ' '))} alerts for "
            f"{html.escape(sub.run_id.split(':')[0])} at {html.escape(sub.station)}.")
    return HTMLResponse(_PAGE.format(title="Alerts stopped", text=text))


@router.get("/alerts", response_model=list[AlertEvent])
def list_alerts(request: Request, session: Annotated[str | None, Query()] = None):
    return alert_service(request).events(session)
