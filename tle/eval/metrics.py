"""Scoring of residual-quantile forecasts (Phase 2 evaluator).

Inputs follow tle.features.contract:
  ex    : example table (EXAMPLE_SCHEMA columns; at least run_id, service_date, r,
          label_eligible, horizon_min or horizon_bucket, plus any `by` columns).
  preds : {model_name: frame with q10, q50, q90}, one row per example row, SAME ORDER.

Predicted ETA error (minutes) = q50 - r   (positive = predicted too late).
All scoring uses label_eligible rows with non-null r and COMMON SUPPORT
(every model in `preds` has a non-null q50 on the row).
"""
from __future__ import annotations

from collections.abc import Sequence

import numpy as np
import polars as pl

from tle.features.contract import horizon_bucket_expr

QUANTILES = (0.1, 0.5, 0.9)
NOMINAL = 0.8            # q10..q90
ALPHA = 1.0 - NOMINAL    # interval-score alpha
LARGE_REVISION_MIN = 10.0
_IDX = "_row"


# --------------------------------------------------------------------------- helpers
def _prep_examples(ex: pl.DataFrame, by: Sequence[str]) -> pl.DataFrame:
    if "horizon_bucket" in by and "horizon_bucket" not in ex.columns:
        ex = ex.with_columns(horizon_bucket_expr())
    missing = [c for c in by if c not in ex.columns]
    if missing:
        raise ValueError(f"group columns not in examples: {missing}")
    return ex.with_row_index(_IDX)


def _check_pred(name: str, ex: pl.DataFrame, p: pl.DataFrame) -> None:
    if p.height != ex.height:
        raise ValueError(f"prediction '{name}' has {p.height} rows, examples have {ex.height}")
    if "q50" not in p.columns:
        raise ValueError(f"prediction '{name}' has no q50 column")


def _pred_cols(p: pl.DataFrame) -> pl.DataFrame:
    """q10/q90 default to q50 when absent or null (point-only model => zero width)."""
    q50 = pl.col("q50").cast(pl.Float64)
    cols = [q50.alias("q50")]
    for q in ("q10", "q90"):
        cols.append(pl.col(q).cast(pl.Float64).fill_null(q50).alias(q) if q in p.columns
                    else q50.alias(q))
    return p.select(cols)


def common_support(ex: pl.DataFrame, preds: dict[str, pl.DataFrame],
                   by: Sequence[str] = ()) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Return (long frame, support summary).

    long frame: one row per (model, example row on common support) with keys, `by`
    columns, r, q10/q50/q90.
    support summary: model, n_eligible, n_missing_own (model's own null q50 on eligible
    rows), n_used (common support), n_dropped (= n_eligible - n_used).
    """
    if not preds:
        raise ValueError("preds is empty")
    ex = _prep_examples(ex, by)
    keep = list(dict.fromkeys([_IDX, "run_id", "service_date", *by, "r"]))
    elig_mask = (ex["label_eligible"].fill_null(False) & ex["r"].is_not_null()).to_numpy()
    support = elig_mask.copy()
    own_missing = {}
    for name, p in preds.items():
        _check_pred(name, ex, p)
        ok = p["q50"].is_not_null().to_numpy()
        own_missing[name] = int((elig_mask & ~ok).sum())
        support &= ok
    mask = pl.Series(support)
    base = ex.select(keep).with_columns(pl.col("r").cast(pl.Float64)).filter(mask)
    parts = []
    for name, p in preds.items():
        q = _pred_cols(p).filter(mask)
        parts.append(pl.concat([base, q], how="horizontal")
                     .with_columns(pl.lit(name).alias("model")))
    long = pl.concat(parts, how="vertical")
    n_el, n_used = int(elig_mask.sum()), int(support.sum())
    summary = pl.DataFrame({
        "model": list(preds),
        "n_eligible": [n_el] * len(preds),
        "n_missing_own": [own_missing[m] for m in preds],
        "n_used": [n_used] * len(preds),
        "n_dropped": [n_el - n_used] * len(preds),
    })
    return long, summary


def _row_metrics(long: pl.DataFrame) -> pl.DataFrame:
    r, q10, q50, q90 = (pl.col(c) for c in ("r", "q10", "q50", "q90"))
    err = q50 - r

    def pin(q: pl.Expr, tau: float) -> pl.Expr:
        u = r - q
        return pl.max_horizontal(tau * u, (tau - 1.0) * u)

    lo = pl.min_horizontal(q10, q90)
    hi = pl.max_horizontal(q10, q90)
    iscore = ((hi - lo)
              + (2.0 / ALPHA) * (lo - r).clip(lower_bound=0.0)
              + (2.0 / ALPHA) * (r - hi).clip(lower_bound=0.0))
    return long.with_columns(
        err.alias("err"),
        err.abs().alias("ae"),
        (err.abs() <= 5.0).cast(pl.Float64).alias("within5"),
        ((q10 <= r) & (r <= q90)).cast(pl.Float64).alias("cov"),
        (q90 - q10).alias("width"),
        ((pin(q10, 0.1) + pin(q50, 0.5) + pin(q90, 0.9)) / 3.0).alias("pinball"),
        iscore.alias("iscore"),
    )


_ROW_COLS = ("ae", "err", "within5", "cov", "width", "pinball", "iscore")


def _final_aggs(n_expr: pl.Expr) -> list[pl.Expr]:
    return [
        n_expr,
        pl.col("run_id").n_unique().alias("n_runs"),
        pl.col("ae").mean().alias("mae"),
        pl.col("ae").median().alias("median_ae"),
        pl.col("ae").quantile(0.9, interpolation="linear").alias("p90_ae"),
        pl.col("err").mean().alias("bias"),
        pl.col("within5").mean().alias("within5"),
        pl.col("cov").mean().alias("coverage"),
        pl.col("width").median().alias("width_median"),
        pl.col("pinball").mean().alias("pinball"),
        pl.col("iscore").mean().alias("interval_score"),
    ]


# --------------------------------------------------------------------------- public API
def score(ex: pl.DataFrame, preds: dict[str, pl.DataFrame], *,
          by: Sequence[str] = ("horizon_bucket",), unit: str = "forecast",
          return_support: bool = False):
    """Per (model, group) scores on common support.

    unit="forecast": every forecast row weighs equally.
    unit="run": per-row metrics are first averaged per run_id (within model x group), then
    the run means are averaged (median_ae/p90_ae/width_median are taken over run means).
    `n` is always the number of forecast rows; `n_runs` the number of distinct runs.
    Empty `by` gives a single group column `group` = "all".
    With return_support=True returns (table, support_summary).
    """
    by = list(by)
    if unit not in ("forecast", "run"):
        raise ValueError("unit must be 'forecast' or 'run'")
    long, support = common_support(ex, preds, by)
    m = _row_metrics(long)
    if not by:
        m = m.with_columns(pl.lit("all").alias("group"))
        gcols = ["group"]
    else:
        gcols = by
    keys = ["model", *gcols]
    if unit == "forecast":
        out = m.group_by(keys).agg(_final_aggs(pl.len().cast(pl.Int64).alias("n")))
    else:
        per_run = m.group_by([*keys, "run_id"]).agg(
            pl.len().alias("_n"), *[pl.col(c).mean() for c in _ROW_COLS])
        out = per_run.group_by(keys).agg(_final_aggs(pl.col("_n").sum().cast(pl.Int64).alias("n")))
    order = {name: i for i, name in enumerate(preds)}
    out = (out.with_columns(pl.col("model").replace_strict(order, return_dtype=pl.Int32).alias("_o"))
              .sort(["_o", *gcols]).drop("_o"))
    return (out, support) if return_support else out


def paired_improvement(ex: pl.DataFrame, preds: dict[str, pl.DataFrame], *,
                       base: str = "carry_forward", model: str,
                       by: Sequence[str] = ("horizon_bucket",), n_boot: int = 200,
                       seed: int = 0) -> pl.DataFrame:
    """MAE of `model` vs `base` on their common support, with a day-cluster bootstrap CI.

    delta = mae_model - mae_base (negative = model better); pct = 100 * delta / mae_base.
    CI: resample whole service_dates with replacement (n_boot draws), recompute the
    pooled delta = sum(ae_model - ae_base) / n per draw, take the 2.5/97.5 percentiles.
    """
    if base not in preds or model not in preds:
        raise ValueError(f"preds must contain both '{base}' and '{model}'")
    by = list(by)
    long, _ = common_support(ex, {base: preds[base], model: preds[model]}, by)
    gcols = by if by else ["group"]
    if not by:
        long = long.with_columns(pl.lit("all").alias("group"))
    long = long.with_columns((pl.col("q50") - pl.col("r")).abs().alias("ae"))
    wide = (long.filter(pl.col("model") == base).select([_IDX, *gcols, "service_date",
                                                         pl.col("ae").alias("ae_b")])
            .join(long.filter(pl.col("model") == model).select([_IDX, pl.col("ae").alias("ae_m")]),
                  on=_IDX, how="inner"))
    daily = (wide.group_by([*gcols, "service_date"])
             .agg(pl.len().alias("n"), pl.col("ae_b").sum().alias("sb"),
                  pl.col("ae_m").sum().alias("sm"))
             .sort([*gcols, "service_date"]))
    rng = np.random.default_rng(seed)
    rows = []
    for key, g in daily.group_by(gcols, maintain_order=True):
        n = g["n"].to_numpy().astype(float)
        sb = g["sb"].to_numpy()
        sm = g["sm"].to_numpy()
        N = n.sum()
        mae_b, mae_m = sb.sum() / N, sm.sum() / N
        d = sm - sb
        k = len(n)
        if n_boot > 0 and k > 0:
            idx = rng.integers(0, k, size=(n_boot, k))
            boot = d[idx].sum(axis=1) / n[idx].sum(axis=1)
            lo, hi = np.percentile(boot, [2.5, 97.5])
        else:
            lo = hi = float("nan")
        rows.append({**dict(zip(gcols, key)), "n": int(N), "n_days": k,
                     "mae_base": mae_b, "mae_model": mae_m, "delta": mae_m - mae_b,
                     "pct": 100.0 * (mae_m - mae_b) / mae_b if mae_b > 0 else float("nan"),
                     "ci_lo": float(lo), "ci_hi": float(hi)})
    out = pl.DataFrame(rows) if rows else pl.DataFrame(
        schema={**{c: pl.Utf8 for c in gcols}, "n": pl.Int64, "n_days": pl.Int64,
                "mae_base": pl.Float64, "mae_model": pl.Float64, "delta": pl.Float64,
                "pct": pl.Float64, "ci_lo": pl.Float64, "ci_hi": pl.Float64})
    return out.select(pl.lit(base).alias("base"), pl.lit(model).alias("model"), pl.all())


def coverage_table(ex: pl.DataFrame, pred: pl.DataFrame, *,
                   by: Sequence[str] = ("horizon_bucket",)) -> pl.DataFrame:
    """n, nominal (0.8), empirical coverage of [q10, q90], median width."""
    t = score(ex, {"_m": pred}, by=by)
    gcols = list(by) if by else ["group"]
    return t.select(*gcols, "n", pl.lit(NOMINAL).alias("nominal"),
                    pl.col("coverage").alias("empirical"), "width_median")


def revision_stats(ex: pl.DataFrame, pred: pl.DataFrame, *,
                   large_min: float = LARGE_REVISION_MIN) -> pl.DataFrame:
    """Stability of successive ETAs for the same (run_id, target_seq), ordered by issue_at.

    ETA offset vs schedule = d_last + q50 (sched_target_arr is fixed per target, so the
    revision is the difference of that). Rows with null q50/d_last are skipped. Labels are
    not needed. Returns one row: n_targets, n_revisions, median_abs_rev, mean_abs_rev,
    share_large (|revision| > large_min minutes).
    """
    _check_pred("pred", ex, pred)
    df = (pl.concat([ex.select("run_id", "target_seq", "issue_at", "d_last"),
                     pred.select(pl.col("q50"))], how="horizontal")
          .filter(pl.col("q50").is_not_null() & pl.col("d_last").is_not_null())
          .with_columns((pl.col("d_last").cast(pl.Float64) + pl.col("q50").cast(pl.Float64))
                        .alias("eta_off"))
          .sort(["run_id", "target_seq", "issue_at"])
          .with_columns(pl.col("eta_off").diff().over(["run_id", "target_seq"]).abs()
                        .alias("rev")))
    revs = df["rev"].drop_nulls()
    n_t = df.select(pl.struct("run_id", "target_seq").n_unique()).item() if df.height else 0
    return pl.DataFrame({
        "n_targets": [int(n_t)],
        "n_revisions": [revs.len()],
        "median_abs_rev": [revs.median() if revs.len() else None],
        "mean_abs_rev": [revs.mean() if revs.len() else None],
        "share_large": [float((revs > large_min).mean()) if revs.len() else None],
    }, schema={"n_targets": pl.Int64, "n_revisions": pl.Int64, "median_abs_rev": pl.Float64,
               "mean_abs_rev": pl.Float64, "share_large": pl.Float64})
