"""Rider-facing judgement calls for Phase 5. Plumbing lives elsewhere; these are yours."""
from __future__ import annotations

from tle.rider.contract import ConnLabel


def classify_connection(worst_min: float | None, best_min: float | None) -> ConnLabel:
    """Label a transfer from its margins (minutes of slack after walking/boarding).

    worst = outbound early departure - inbound late arrival - walk
    best  = outbound late departure  - inbound early arrival - walk

    TODO(you): pick the thresholds (5-10 lines). Things to weigh:
      - A rider with luggage or kids needs more than a 0-minute worst case.
      - "tight" should mean "can work, plan for it", "at_risk" = "start looking at backups".
      - best < 0 means even the optimistic case misses.
    Placeholder until you replace it:
    """
    if worst_min is None or best_min is None:
        return "unknown"
    if best_min < 0:
        return "missed"
    if worst_min >= 10:
        return "comfortable"
    if worst_min >= 0:
        return "tight"
    return "at_risk"


def alert_should_fire(prev_eta_min: float | None, new_eta_min: float, threshold_min: float,
                      confirmations: int) -> bool:
    """Decide whether an ETA change is worth a message.

    prev/new are minutes since midnight of the last *sent* and current ETA; confirmations is
    how many consecutive forecasts have agreed on the change (hysteresis).

    TODO(you): tune (5-10 lines). Too eager = spam riders stop reading; too lazy = they find
    out on the platform. Placeholder: change >= threshold, seen in 2 consecutive forecasts.
    """
    if prev_eta_min is None:
        return False
    return abs(new_eta_min - prev_eta_min) >= threshold_min and confirmations >= 2
