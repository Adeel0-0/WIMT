"""One clock interface for live and replay (design §05).

Every component asks a Clock for "now". Live mode uses wall time; replay mode is a
cursor over a past window that the demo slider can seek.
"""
from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Protocol


class Clock(Protocol):
    def now(self) -> datetime: ...  # always timezone-aware UTC


class WallClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class ReplayClock:
    """Simulated time that advances `speed`x faster than wall time from `start`."""

    def __init__(self, start: datetime, speed: float = 60.0, *, paused: bool = False,
                 _monotonic=time.monotonic):
        if start.tzinfo is None:
            raise ValueError("ReplayClock start must be timezone-aware")
        self._mono = _monotonic
        self._anchor_sim = start.astimezone(UTC)
        self._anchor_real = self._mono()
        self.speed = speed
        # Starting paused freezes exactly at `start`. Pausing after construction would pick up
        # the (speed x) wall time elapsed in between, so a "paused at T" session would read T+ε.
        self.paused = paused
        self._paused_at: datetime | None = self._anchor_sim if paused else None

    def now(self) -> datetime:
        if self.paused and self._paused_at is not None:
            return self._paused_at
        elapsed = (self._mono() - self._anchor_real) * self.speed
        return self._anchor_sim + timedelta(seconds=elapsed)

    def seek(self, t: datetime) -> None:
        self._anchor_sim = t.astimezone(UTC)
        self._anchor_real = self._mono()
        if self.paused:
            self._paused_at = self._anchor_sim

    def pause(self) -> None:
        self._paused_at = self.now()
        self.paused = True

    def resume(self) -> None:
        if self._paused_at is not None:
            self.seek(self._paused_at)
        self.paused = False
        self._paused_at = None
