"""Replay sessions: one `ReplayClock` per browser tab (design §05, §12).

A session owns the clock, an SSE event-id counter, a ring buffer of the last 500 change
events (for `Last-Event-ID` resume) and the last state each stream computed. Sessions
expire after 2 h idle; at most 20 live at once (when full, the least recently used one
is evicted so page reloads never lock a developer out).

Live mode (card C36): when `SessionManager.live` is True (set by the app for a LiveEngine),
sessions get a `LiveClock`: wall time, speed 1, never paused. Requested start/speed/paused at
creation are ignored; a later seek / pause / speed change raises `LiveClockError`, which the
app maps to HTTP 409.
"""
from __future__ import annotations

import logging
import secrets
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime

from tle.core.clock import ReplayClock

log = logging.getLogger(__name__)

IDLE_TTL_S = 2 * 3600
MAX_SESSIONS = 20
RING_SIZE = 500


class LiveClockError(RuntimeError):
    """A replay-only clock operation was attempted on a live session (API -> 409)."""


class LiveClock:
    """Wall-clock session clock for live mode: speed 1, cannot seek or pause."""

    paused = False

    def __init__(self, now_fn=None):
        self._now = now_fn or (lambda: datetime.now(UTC))

    def now(self) -> datetime:
        t = self._now()
        return t.replace(tzinfo=UTC) if t.tzinfo is None else t.astimezone(UTC)

    @property
    def speed(self) -> float:
        return 1.0

    @speed.setter
    def speed(self, value: float) -> None:
        if value != 1.0:
            raise LiveClockError("live session: the clock runs at real time; speed cannot be changed")

    def seek(self, t: datetime) -> None:
        raise LiveClockError("live session: the clock is real time; seeking is only available in replay mode")

    def pause(self) -> None:
        raise LiveClockError("live session: the clock is real time; pausing is only available in replay mode")

    def resume(self) -> None:   # never paused: nothing to resume
        return None


@dataclass
class Session:
    id: str
    clock: ReplayClock | LiveClock
    last_used: float
    seq: int = 0
    ring: deque = field(default_factory=lambda: deque(maxlen=RING_SIZE))  # (id, event, data)
    snapshots: dict = field(default_factory=dict)  # stations tuple -> {run_id: key}
    lock: threading.Lock = field(default_factory=threading.Lock)

    def touch(self, now: float | None = None) -> None:
        self.last_used = time.monotonic() if now is None else now

    def info(self) -> dict:
        return {"session_id": self.id, "at": self.clock.now().isoformat(),
                "speed": self.clock.speed, "paused": self.clock.paused}

    def push(self, event: str, data: str) -> int:
        with self.lock:
            self.seq += 1
            self.ring.append((self.seq, event, data))
            return self.seq

    def since(self, last_id: int) -> tuple[list[tuple[int, str, str]], bool]:
        """Buffered events with id > last_id, and whether the buffer covers the gap."""
        with self.lock:
            items = [e for e in self.ring if e[0] > last_id]
            covered = last_id >= self.seq or (bool(self.ring) and self.ring[0][0] <= last_id + 1)
            return items, covered


class SessionManager:
    def __init__(self, ttl_s: float = IDLE_TTL_S, max_sessions: int = MAX_SESSIONS,
                 monotonic=time.monotonic, *, live: bool = False, now_fn=None):
        self.ttl_s, self.max_sessions, self._mono = ttl_s, max_sessions, monotonic
        self.live = live              # live mode: new sessions get a LiveClock
        self.now_fn = now_fn          # wall-time source for LiveClock (tests)
        self._sessions: dict[str, Session] = {}
        self._lock = threading.Lock()

    def __len__(self) -> int:
        return len(self._sessions)

    def _purge(self) -> None:
        now = self._mono()
        for sid in [s.id for s in self._sessions.values() if now - s.last_used > self.ttl_s]:
            del self._sessions[sid]

    def create(self, start: datetime, speed: float, paused: bool = False) -> Session:
        if start.tzinfo is None:
            start = start.replace(tzinfo=UTC)
        with self._lock:
            self._purge()
            while len(self._sessions) >= self.max_sessions:
                lru = min(self._sessions.values(), key=lambda s: s.last_used)
                log.info("replay session limit reached; evicting %s", lru.id)
                del self._sessions[lru.id]
            clock = (LiveClock(self.now_fn) if self.live
                     else ReplayClock(start, speed, paused=paused))
            sess = Session(id=secrets.token_urlsafe(9), clock=clock, last_used=self._mono())
            self._sessions[sess.id] = sess
            return sess

    def get(self, sid: str) -> Session | None:
        with self._lock:
            self._purge()
            sess = self._sessions.get(sid)
            if sess is not None:
                sess.touch(self._mono())
            return sess

    @staticmethod
    def update(sess: Session, at: datetime | None = None, speed: float | None = None,
               paused: bool | None = None) -> Session:
        clock = sess.clock
        if speed is not None and speed != clock.speed:
            now = clock.now()
            clock.speed = speed
            clock.seek(now)          # re-anchor so the change does not jump simulated time
        if at is not None:
            clock.seek(at if at.tzinfo else at.replace(tzinfo=UTC))
        if paused is True and not clock.paused:
            clock.pause()
        elif paused is False and clock.paused:
            clock.resume()
        return sess
