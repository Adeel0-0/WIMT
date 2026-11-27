"""Rider-facing policy decisions. These are judgement calls, not plumbing.

overdue_policy: the model predicted the train would reach a stop by now, but no arrival
has been reported. What should the rider see?
"""
from __future__ import annotations

from datetime import datetime, timedelta

from tle.serve.contract import StopForecast


def overdue_policy(fc: StopForecast, now: datetime) -> StopForecast:
    """Return the forecast to display for a stop whose median ETA is already in the past.

    TODO(you): decide this (5-10 lines). Options and trade-offs:
      - Hold: keep the ETA where it was and mark `overdue=True` ("awaiting confirmation").
        Honest about missing evidence, but the ETA shown is in the past.
      - Slide: move the ETA to `now` (+ a few minutes) every refresh. Looks live, but it
        invents progress the data does not show (the research brief warns against this).
      - Widen: keep the median, extend `window.hi` to at least `now + k` so the window still
        contains plausible arrivals.
    The engine calls this only when fc.eta < now and the stop has no reported arrival.

    Placeholder until you replace it: hold the ETA, mark overdue, keep the window but make
    sure its upper edge is not already in the past.
    """
    w = fc.window
    if w is not None and w.hi < now:
        w = w.model_copy(update={"hi": now + timedelta(minutes=5)})
    return fc.model_copy(update={"overdue": True, "window": w,
                                 "reasons": [*fc.reasons, "Awaiting arrival confirmation"]})
