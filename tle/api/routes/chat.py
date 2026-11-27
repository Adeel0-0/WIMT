"""POST /api/v1/chat — Claude rail enquiry assistant (card C21).

Client: `app.state.chat_client` if set (tests inject a fake); otherwise a real
`anthropic.Anthropic()` is built once, only when ANTHROPIC_API_KEY is set. Without either the
route answers 503 {"detail": "Chat needs ANTHROPIC_API_KEY on the server."}.
Time: `at` (UTC if naive) > `session` clock > the engine's replay default start.

Rate limit (C30): per client IP and per replay session, sliding windows on wall time —
TLE_CHAT_PER_MIN (default 6) per minute and TLE_CHAT_PER_DAY (default 60) per 24 h; 0 disables
that window. Over the limit -> 429 with `Retry-After` (seconds) and a calm `detail`. Only
requests that reach the assistant count (a 503 "no key" answer does not use up the quota).
The limiter lives on `app.state.chat_limiter` (tests may replace it).
"""
from __future__ import annotations

import logging
import math
import os
import threading
import time
from collections import defaultdict, deque
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Request

from tle.api.routes.v1 import get_engine
from tle.rider.agent import RailAssistant
from tle.rider.contract import ChatRequest, ChatResponse

log = logging.getLogger("tle.api.chat")
router = APIRouter(prefix="/api/v1")
NO_KEY = "Chat needs ANTHROPIC_API_KEY on the server."


def _env_int(name: str, default: int) -> int:
    try:
        return max(0, int(os.environ.get(name, default)))
    except ValueError:
        return default


class ChatLimiter:
    """Sliding-window limiter keyed by ("ip", addr) and ("session", id); wall-clock seconds."""

    def __init__(self, per_min: int | None = None, per_day: int | None = None, clock=time.monotonic):
        self.per_min = _env_int("TLE_CHAT_PER_MIN", 6) if per_min is None else per_min
        self.per_day = _env_int("TLE_CHAT_PER_DAY", 60) if per_day is None else per_day
        self.clock = clock
        self._hits: dict[tuple, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, keys: list[tuple]) -> int | None:
        """Record one request for every key and return None, or return the seconds to wait
        (nothing recorded) when any key is over a limit."""
        now = self.clock()
        with self._lock:
            wait = 0.0
            for k in keys:
                q = self._hits[k]
                while q and now - q[0] >= 86_400:
                    q.popleft()
                if self.per_day and len(q) >= self.per_day:
                    wait = max(wait, q[-self.per_day] + 86_400 - now)
                recent = [t for t in q if now - t < 60]
                if self.per_min and len(recent) >= self.per_min:
                    wait = max(wait, recent[-self.per_min] + 60 - now)
            if wait > 0:
                return max(1, math.ceil(wait))
            for k in keys:
                self._hits[k].append(now)
            return None


def _limiter(request: Request) -> ChatLimiter:
    st = request.app.state
    lim = getattr(st, "chat_limiter", None)
    if lim is None:
        lim = st.chat_limiter = ChatLimiter()
    return lim


def _rate_limit(request: Request, req: ChatRequest) -> None:
    keys: list[tuple] = [("ip", request.client.host if request.client else "unknown")]
    if req.session:
        keys.append(("session", req.session))
    wait = _limiter(request).check(keys)
    if wait is not None:
        when = f"{wait} s" if wait < 120 else f"{math.ceil(wait / 60)} min"
        raise HTTPException(429, f"That's a lot of questions in a short time. Please try again in {when}.",
                            headers={"Retry-After": str(wait)})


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
    _rate_limit(request, req)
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
