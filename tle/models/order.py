"""Order constraint: within one forecast (same issue point), later stops cannot arrive earlier.

For each forecast group (run_id, issue_seq, issue_event, issue_at) sorted by target_seq, the ETA
of each quantile  eta_q = sched_target_arr_min + d_last + q  is replaced by its running max along
target_seq and converted back to a residual. Applying a running max to each quantile separately
preserves q10 <= q50 <= q90; a final clamp guarantees it.
"""
from __future__ import annotations

import polars as pl

from tle.features.contract import PRED_SCHEMA

GROUP_KEYS = ["run_id", "issue_seq", "issue_event", "issue_at"]
QCOLS = list(PRED_SCHEMA)


def monotone(ex: pl.DataFrame, pred: pl.DataFrame) -> pl.DataFrame:
    if ex.height != pred.height:
        raise ValueError(f"ex ({ex.height}) and pred ({pred.height}) row counts differ")
    base = (pl.col("sched_target_arr").dt.epoch("ms").cast(pl.Float64) / 60000.0
            + pl.col("d_last").cast(pl.Float64).fill_null(0.0))
    df = pl.concat([ex.select(GROUP_KEYS + ["target_seq", "sched_target_arr", "d_last"]),
                    pred.select(QCOLS)], how="horizontal").with_row_index("_i")
    df = df.with_columns(base.alias("_base"))
    df = df.with_columns([(pl.col("_base") + pl.col(c).cast(pl.Float64)).alias(f"_eta_{c}") for c in QCOLS])
    df = df.sort(GROUP_KEYS + ["target_seq", "_i"], maintain_order=True, nulls_last=True)
    df = df.with_columns([pl.col(f"_eta_{c}").cum_max().over(GROUP_KEYS).alias(f"_cm_{c}") for c in QCOLS])
    # Only rows whose ETA is actually raised are rewritten (others keep their exact float32 value).
    # A null q stays null; cum_max skips nulls, so later rows still see the running max.
    df = df.with_columns([
        pl.when(pl.col(f"_cm_{c}") > pl.col(f"_eta_{c}"))
        .then(pl.col(f"_cm_{c}") - pl.col("_base"))
        .otherwise(pl.col(c).cast(pl.Float64)).alias(c)
        for c in QCOLS
    ]).sort("_i")
    q10, q50, q90 = (pl.col(c) for c in QCOLS)
    return df.select([
        pl.min_horizontal(q10, q50).cast(pl.Float32).alias("q10"),
        q50.cast(pl.Float32).alias("q50"),
        pl.max_horizontal(q90, q50).cast(pl.Float32).alias("q90"),
    ])
