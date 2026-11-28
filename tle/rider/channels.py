"""Alert delivery channels (card C20).

Every channel has `send(sub, event) -> (delivered: bool, reason: str | None)`.

* InAppChannel — per-session ring buffer read by GET /api/v1/alerts and pushed over SSE.
  Always delivers.
* TelegramChannel(token, transport) — formats MarkdownV2-safe text and calls
  `transport.send(chat_id, text)`. No token => disabled (delivered=False, reason given).
  Rate limit: at most 1 message per chat per 10 s (wall clock; Telegram's own limits are
  wall-clock too). Over-limit messages are not queued; they stay visible in-app.
  The transport is injected: tests use a fake. `HttpTelegramTransport` is the real one and
  is only built by `telegram_from_env()` when the user has set TELEGRAM_BOT_TOKEN *and*
  opted in with TLE_TELEGRAM_SEND=1. Nothing in this module talks to the network on import.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import urllib.request
from collections import defaultdict, deque
from typing import Protocol

from tle.rider.contract import AlertEvent, Subscription

log = logging.getLogger(__name__)

IN_APP_RING = 200
RATE_LIMIT_S = 10.0
_MD_SPECIAL = re.compile(r"([_*\[\]()~`>#+\-=|{}.!\\])")


def md_escape(text: str) -> str:
    """Escape Telegram MarkdownV2 special characters."""
    return _MD_SPECIAL.sub(r"\\\1", text)


class InAppChannel:
    name = "in_app"

    def __init__(self, size: int = IN_APP_RING):
        self._rings: dict[str | None, deque] = defaultdict(lambda: deque(maxlen=size))
        self._lock = threading.Lock()

    def send(self, sub: Subscription, ev: AlertEvent) -> tuple[bool, str | None]:
        return True, None                     # stored by the service once delivery is final

    def store(self, session: str | None, ev: AlertEvent) -> None:
        with self._lock:
            self._rings[session].append(ev)

    def list(self, session: str | None) -> list[AlertEvent]:
        with self._lock:
            return list(reversed(self._rings.get(session, ())))


class TelegramTransport(Protocol):
    def send(self, chat_id: str, text: str) -> None: ...   # raise on failure


class HttpTelegramTransport:
    """Real Bot API transport (sendMessage, MarkdownV2). Only used after explicit opt-in."""

    def __init__(self, token: str, timeout_s: float = 5.0):
        self._url = f"https://api.telegram.org/bot{token}/sendMessage"
        self.timeout_s = timeout_s

    def send(self, chat_id: str, text: str) -> None:
        body = json.dumps({"chat_id": chat_id, "text": text, "parse_mode": "MarkdownV2",
                           "disable_web_page_preview": True}).encode()
        req = urllib.request.Request(self._url, data=body,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=self.timeout_s) as r:  # noqa: S310 — fixed https URL
            if r.status != 200:
                raise RuntimeError(f"telegram HTTP {r.status}")


class TelegramChannel:
    name = "telegram"

    def __init__(self, token: str | None, transport: TelegramTransport | None = None, *,
                 base_url: str = "", rate_limit_s: float = RATE_LIMIT_S, monotonic=time.monotonic):
        self.token = token or None
        self.transport = transport
        self.base_url = base_url.rstrip("/")
        self.rate_limit_s = rate_limit_s
        self._mono = monotonic
        self._last: dict[str, float] = {}
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self.token is not None and self.transport is not None

    def format(self, ev: AlertEvent) -> str:
        url = f"{self.base_url}{ev.unsubscribe_url}"
        return (f"*{md_escape(ev.title)}*\n{md_escape(ev.body)}\n\n"
                f"[{md_escape('Stop these alerts')}]({url.replace(')', '%29')})")

    def send(self, sub: Subscription, ev: AlertEvent) -> tuple[bool, str | None]:
        if self.token is None:
            return False, "telegram disabled: TELEGRAM_BOT_TOKEN not set"
        if self.transport is None:
            return False, "telegram disabled: no transport"
        chat = sub.telegram_chat_id
        if not chat:
            return False, "no telegram_chat_id"
        with self._lock:
            now = self._mono()
            last = self._last.get(chat)
            if last is not None and now - last < self.rate_limit_s:
                return False, "rate limited (1 message / 10 s per chat)"
            self._last[chat] = now
        try:
            self.transport.send(chat, self.format(ev))
        except Exception as e:  # noqa: BLE001 — delivery failure is reported, never raised
            return False, f"telegram send failed: {type(e).__name__}"
        return True, None


def telegram_from_env(env: dict | None = None) -> TelegramChannel:
    """TelegramChannel configured from env; disabled unless token AND opt-in are present."""
    env = os.environ if env is None else env
    token = env.get("TELEGRAM_BOT_TOKEN") or None
    opted_in = env.get("TLE_TELEGRAM_SEND") == "1"
    transport = HttpTelegramTransport(token) if token and opted_in else None
    if token and not opted_in:
        log.info("TELEGRAM_BOT_TOKEN set but TLE_TELEGRAM_SEND!=1: telegram alerts stay disabled")
    return TelegramChannel(token if transport else None, transport,
                           base_url=env.get("TLE_PUBLIC_BASE_URL", ""))
