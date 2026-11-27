"""Rider-facing judgement calls for Phase 5 (defaults chosen 2026-11-27)."""
from __future__ import annotations

from tle.rider.contract import ConnLabel

COMFORTABLE_MIN = 10.0     # worst-case slack that needs no planning
PAIRED_MIN_N = 10          # past days needed before history may move a label
PAIRED_STRONG = 0.90       # history this good lifts at_risk -> tight
PAIRED_WEAK = 0.60         # history this bad lowers tight/comfortable one step
MIN_ALERT_SHIFT = 5.0      # never alert on shifts smaller than this, whatever the threshold
MIN_CONFIRMATIONS = 2      # consecutive forecasts that must agree before an alert fires


def classify_connection(worst_min: float | None, best_min: float | None,
                        paired_rate: float | None = None, paired_n: int | None = None) -> ConnLabel:
    """Label a transfer from its margins (minutes of slack after walking/boarding).

    worst = outbound early departure - inbound late arrival - walk
    best  = outbound late departure  - inbound early arrival - walk

    Margins decide first: best < 0 -> missed; worst >= 10 -> comfortable; worst >= 0 -> tight;
    otherwise at_risk. Then, with >= 10 past days of paired history for the same two trains
    at the same station: >= 90% made it lifts at_risk to tight (the two windows are rarely
    both at their bad ends together); < 60% lowers comfortable/tight by one step. History
    never turns "missed" into anything else and never awards "comfortable" on its own.
    """
    if worst_min is None or best_min is None:
        return "unknown"
    if best_min < 0:
        return "missed"
    label: ConnLabel = ("comfortable" if worst_min >= COMFORTABLE_MIN
                        else "tight" if worst_min >= 0 else "at_risk")
    if paired_rate is not None and (paired_n or 0) >= PAIRED_MIN_N:
        if label == "at_risk" and paired_rate >= PAIRED_STRONG:
            label = "tight"
        elif paired_rate < PAIRED_WEAK:
            label = {"comfortable": "tight", "tight": "at_risk"}.get(label, label)
    return label


def alert_should_fire(prev_eta_min: float | None, new_eta_min: float, threshold_min: float,
                      confirmations: int) -> bool:
    """Decide whether an ETA change is worth a message.

    prev/new are minutes since midnight of the last *sent* and current ETA; confirmations is
    how many consecutive forecasts have agreed on the change (hysteresis).

    Fires when the shift is at least the rider's threshold (and never below 5 min, so a
    misconfigured 1-minute threshold can't spam) and two consecutive forecasts agree.
    """
    if prev_eta_min is None:
        return False
    shift = abs(new_eta_min - prev_eta_min)
    return shift >= max(threshold_min, MIN_ALERT_SHIFT) and confirmations >= MIN_CONFIRMATIONS
