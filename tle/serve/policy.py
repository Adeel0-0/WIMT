"""Rider-facing policy decisions. These are judgement calls, not plumbing.

overdue_policy: the model predicted the train would reach a stop by now, but no arrival
has been reported. What should the rider see?
"""
from __future__ import annotations

from datetime import datetime, timedelta

from tle.serve.contract import StopForecast


def overdue_policy(fc: StopForecast, now: datetime) -> StopForecast:
    """Return the forecast to display for a stop whose median ETA is already in the past.

    Policy (default chosen 2026-11-27): HOLD + WIDEN.
      - The median ETA is held where the model put it; it is never slid forward, because
        sliding invents progress the data doesn't show (research brief).
      - The window's late edge is pushed to at least now + 10 min, so the displayed range
        still contains where the train plausibly is.
      - The rider is told plainly that the arrival is unconfirmed and for how long.
    The engine calls this only when fc.eta < now and the stop has no reported arrival.
    """
    late_by = (now - fc.eta).total_seconds() / 60 if fc.eta is not None else 0.0
    w = fc.window
    if w is not None and w.hi < now + timedelta(minutes=OVERDUE_HI_MARGIN_MIN):
        w = w.model_copy(update={"hi": now + timedelta(minutes=OVERDUE_HI_MARGIN_MIN)})
    note = ("Awaiting arrival confirmation" if late_by < 30
            else f"Arrival not confirmed {late_by:.0f} min after the expected time")
    return fc.model_copy(update={"overdue": True, "window": w, "reasons": [*fc.reasons, note]})


OVERDUE_HI_MARGIN_MIN = 10
