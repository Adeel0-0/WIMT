"""Which actual times may be used as scoring labels.

Adapters call `label_eligible_expr()` to fill `actual.label_eligible`; `jobs/relabel.py`
recomputes it for data already in the lake when this policy changes.
Inputs available as columns on the `actual` frame:
  arr_reported (bool|null)  True = station reported, False = NTES-filled estimate, null = unknown
  run_quality  (float|null) share of the run's times that were reported (0..1)
  source       (str)        e.g. "pjay_live", "pjay_2025", "iitkgp"
  act_arr      (datetime|null)
  arr_delay_min (int|null)

Policy (default chosen 2026-11-27):
- Live feeds that say who reported a time: only station-REPORTED arrivals count. NTES-filled
  estimates are excluded because they may be back-filled from the schedule after the fact.
- Archives with no reported flag (pjay_2025, iitkgp): arrivals count, because there is no
  better signal and they carry a full year incl. winter fog. They are weaker labels
  (reconstructed as schedule + one delay), so training may down-weight them by source and the
  held-out scoreboard is ALWAYS computed on live, station-reported labels only.
- Any source: the arrival must exist and its delay must be plausible (-60 .. +1440 min).
  Implausible jumps between consecutive stops are caught by validation run flags, not here.
"""
from __future__ import annotations

import polars as pl

ARCHIVE_SOURCES = ("pjay_2025", "iitkgp")
DELAY_MIN, DELAY_MAX = -60, 1440


def label_eligible_expr() -> pl.Expr:
    has_time = pl.col("act_arr").is_not_null()
    delay = pl.col("arr_delay_min")
    plausible = delay.is_null() | delay.is_between(DELAY_MIN, DELAY_MAX)
    reported = pl.col("arr_reported") == True  # noqa: E712
    archive = pl.col("arr_reported").is_null() & pl.col("source").is_in(ARCHIVE_SOURCES)
    return (has_time & plausible & (reported | archive)).fill_null(False)
