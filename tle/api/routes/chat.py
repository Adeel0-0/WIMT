"""POST /api/v1/chat — Claude rail enquiry assistant (card C21).

Client: `app.state.chat_client` if set (tests inject a fake); otherwise a real
`anthropic.Anthropic()` is built once, only when ANTHROPIC_API_KEY is set. Without either the
route answers 503 {"detail": "Chat needs ANTHROPIC_API_KEY on the server."}.
Time: `at` (UTC if naive) > `session` clock > the engine's replay default start.
"""
from __future__ import annotations

import logging
import os
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Request

from tle.api.routes.v1 import get_engine
from tle.rider.agent import RailAssistant
from tle.rider.contract import ChatRequest, ChatResponse

log = logging.getLogger("tle.api.chat")
router = APIRouter(prefix="/api/v1")
NO_KEY = "Chat needs ANTHROPIC_API_KEY on the server."


def _client(request: Request):
    state = request.app.state
    client = getattr(state, "chat_client", None)
    if client is not None:
        return client
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise HTTPException(503, NO_KEY)
    import anthropic  # noqa: PLC0415 — only imported for real use

    state.chat_client = anthropic.Anthropic()
    return state.chat_client


def _resolve_at(request: Request, req: ChatRequest, engine) -> datetime:
    if req.at is not None:
        at = req.at
        return at.replace(tzinfo=UTC) if at.tzinfo is None else at.astimezone(UTC)
    if req.session:
        sess = request.app.state.sessions.get(req.session)
        if sess is None:
            raise HTTPException(404, f"unknown or expired replay session {req.session!r}")
        return sess.clock.now()
    return engine.replay_info().default_start


@router.post("/chat", response_model=ChatResponse)
def chat(request: Request, req: ChatRequest) -> ChatResponse:
    engine = get_engine(request)
    client = _client(request)
    at = _resolve_at(request, req, engine)
    max_turns = getattr(request.app.state, "chat_max_turns", 6)
    assistant = RailAssistant(engine, client=client, max_turns=max_turns)
    try:
        return assistant.answer(req, at)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    except HTTPException:
        raise
    except Exception as e:  # upstream (Anthropic) failures -> 502, without leaking details
        try:
            import anthropic  # noqa: PLC0415
            upstream = isinstance(e, anthropic.APIError)
        except ImportError:
            upstream = False
        if not upstream:
            raise
        log.warning("chat upstream error: %s", type(e).__name__)
        status = getattr(e, "status_code", None)
        if status == 429:
            raise HTTPException(503, "Chat is rate limited; try again shortly.") from e
        raise HTTPException(502, "Chat service error; try again.") from e
