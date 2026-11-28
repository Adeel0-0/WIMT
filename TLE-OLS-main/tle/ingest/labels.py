"""Which actual times may be used as scoring labels.

This is a judgement call, not plumbing, so it lives in one small function.
Adapters call `label_eligible_expr()` to fill `actual.label_eligible`.
Inputs available as columns on the `actual` frame:
  arr_reported (bool|null)  True = station reported, False = NTES-filled estimate, null = unknown
  run_quality  (float|null) share of the run's times that were reported (0..1)
  source       (str)        e.g. "pjay_live", "pjay_2025", "iitkgp"
  act_arr      (datetime|null)
"""
from __future__ import annotations

import polars as pl


def label_eligible_expr() -> pl.Expr:
    # TODO(you): decide the label policy (5-10 lines). Trade-offs:
    #  - Only arr_reported == True: cleanest labels, but drops stations that never report.
    #  - Also accept unknown (null) for archives like pjay_2025 / iitkgp: far more rows,
    #    but those times are reconstructed (sched + one delay), so they are weaker labels.
    #  - A run_quality floor (e.g. >= 0.6) removes runs where most times were estimated.
    # Conservative placeholder until you replace it:
    return (pl.col("act_arr").is_not_null() & (pl.col("arr_reported") == True)).fill_null(False)  # noqa: E712
