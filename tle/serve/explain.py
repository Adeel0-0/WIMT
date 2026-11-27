"""Human-readable reasons and explain views (card C15).

Reasons are short and evidence-based (IST clock times). Contributions are LightGBM
pred_contrib values of the q50 booster in minutes of the residual: they explain the model's
estimate, not confirmed causes.
"""
from __future__ import annotations

from datetime import datetime, timedelta

import numpy as np

from tle.serve.contract import Contribution

IST = timedelta(hours=5, minutes=30)
HIST_MIN_N = 20
HIST_MIN_ABS = 2      # do not mention typical gains/losses under 2 min
TOP_K = 8


def ist(t: datetime | None) -> str:
    return "?" if t is None else (t + IST).strftime("%H:%M")


def delay_phrase(d: float | None) -> str:
    if d is None:
        return "delay unknown"
    d = int(round(d))
    if d == 0:
        return "on time"
    return f"{d} min late" if d > 0 else f"{-d} min early"


def evidence_reason(event: str, station: str, delay: float | None, at: datetime) -> str:
    verb = "Left" if event == "DEP" else "Reached"
    return f"{verb} {station} {delay_phrase(delay)} at {ist(at)} IST"


def age_reason(age_min: float) -> str:
    return f"Last report {int(round(age_min))} min ago"


def hist_reason(delta: float | None, n: int | None, station: str) -> str | None:
    if delta is None or n is None or n < HIST_MIN_N or delta != delta:
        return None
    k = int(round(delta))
    if abs(k) < HIST_MIN_ABS:
        return None
    return (f"This train usually gains {-k} min before {station}" if k < 0
            else f"This train usually loses {k} min before {station}")


def changed_list(cur: dict, prev: dict | None, age_min: float, tier: str) -> list[str]:
    """cur/prev: {event, station, delay, at}."""
    out = [f"New report: {evidence_reason(cur['event'], cur['station'], cur['delay'], cur['at'])}"]
    if prev is None:
        out.append("First report of this run")
    else:
        out.append(f"Previous report: {evidence_reason(prev['event'], prev['station'], prev['delay'], prev['at'])}")
        if cur["delay"] is not None and prev["delay"] is not None:
            dd = int(round(cur["delay"] - prev["delay"]))
            out.append("Delay unchanged" if dd == 0 else
                       f"Delay {'up' if dd > 0 else 'down'} {abs(dd)} min "
                       f"({delay_phrase(prev['delay'])} -> {delay_phrase(cur['delay'])})")
    out.append(f"Evidence age {int(round(age_min))} min ({tier})")
    return out


def top_contributions(contrib: np.ndarray, names: list[str], values: dict, k: int = TOP_K) -> list[Contribution]:
    """contrib: one row (n_features + 1, last = bias)."""
    c = np.asarray(contrib[: len(names)], dtype=float)
    order = np.argsort(-np.abs(c))[:k]
    out = []
    for j in order:
        v = values.get(names[j])
        if isinstance(v, float):
            v = None if v != v else round(v, 3)
        out.append(Contribution(feature=names[j], value=v, minutes=round(float(c[j]), 3)))
    return out
