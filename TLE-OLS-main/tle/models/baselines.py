"""Baseline predictors of the residual r = y_arr_delay - d_last (contract: tle/features/contract.py).

Every predictor returns a DataFrame with exactly PRED_SCHEMA columns (q10, q50, q90), one row
per input row, same order.

* schedule_baseline : r_hat = -d_last for all quantiles  (ETA = published schedule)
* carry_forward     : r_hat = 0                          (ETA = schedule + current delay)
* HistoricalRecovery: empirical quantiles of r by (train_no, issue_station, target_station),
                      backing off to (target_station, horizon_bucket) -> (horizon_bucket) -> global.
"""
from __future__ import annotations

import json
from pathlib import Path

import polars as pl

from tle.features.contract import PRED_SCHEMA, horizon_bucket_expr

QUANTILES = {"q10": 0.1, "q50": 0.5, "q90": 0.9}
QCOLS = list(PRED_SCHEMA)


def _const_pred(ex: pl.DataFrame, expr: pl.Expr) -> pl.DataFrame:
    vals = ex.select(expr.cast(pl.Float32).alias("v")).get_column("v")
    return pl.DataFrame({c: vals.cast(t) for c, t in PRED_SCHEMA.items()})


def schedule_baseline(ex: pl.DataFrame) -> pl.DataFrame:
    """ETA = published schedule: r_hat = -d_last (null d_last -> 0, i.e. carry-forward of nothing)."""
    return _const_pred(ex, -pl.col("d_last").fill_null(0.0))


def carry_forward(ex: pl.DataFrame) -> pl.DataFrame:
    """ETA = schedule + current delay: r_hat = 0."""
    return pl.DataFrame({c: pl.Series(c, [0.0] * ex.height, t) for c, t in PRED_SCHEMA.items()})


def _train_rows(ex: pl.DataFrame) -> pl.DataFrame:
    return ex.filter(pl.col("label_eligible").fill_null(False) & pl.col("r").is_not_null()
                     & pl.col("r").is_not_nan())


class HistoricalRecovery:
    """Empirical residual quantiles with hierarchical backoff.

    A group is used only if it has >= min_n training rows; otherwise the next level is tried.
    The global level is always available (fit raises if there are no eligible rows).
    Quantiles use linear interpolation (numpy default).
    """

    LEVELS: list[tuple[str, ...]] = [
        ("train_no", "issue_station", "target_station"),
        ("target_station", "horizon_bucket"),
        ("horizon_bucket",),
        (),
    ]
    VERSION = "historical_recovery/1"

    def __init__(self, min_n: int = 20):
        self.min_n = int(min_n)
        self.tables: list[pl.DataFrame] = []
        self.train_rows = 0

    @staticmethod
    def _with_bucket(ex: pl.DataFrame) -> pl.DataFrame:
        if "horizon_bucket" in ex.columns:
            return ex
        return ex.with_columns(horizon_bucket_expr())

    def fit(self, train_ex: pl.DataFrame) -> "HistoricalRecovery":
        tr = self._with_bucket(_train_rows(train_ex))
        if tr.height == 0:
            raise ValueError("HistoricalRecovery.fit: no label_eligible rows with non-null r")
        self.train_rows = tr.height
        aggs = [pl.col("r").quantile(q, interpolation="linear").cast(pl.Float32).alias(c)
                for c, q in QUANTILES.items()] + [pl.len().alias("n")]
        self.tables = []
        for keys in self.LEVELS:
            if keys:
                t = tr.group_by(list(keys)).agg(aggs).filter(pl.col("n") >= self.min_n)
            else:
                t = tr.select(aggs)
            self.tables.append(t)
        return self

    def predict(self, ex: pl.DataFrame) -> pl.DataFrame:
        if not self.tables:
            raise RuntimeError("HistoricalRecovery not fitted")
        df = self._with_bucket(ex).select(
            ["train_no", "issue_station", "target_station", "horizon_bucket"]
        ).with_row_index("_i")
        out = df
        for lvl, (keys, t) in enumerate(zip(self.LEVELS, self.tables)):
            ren = {c: f"{c}__{lvl}" for c in QCOLS}
            tt = t.select(list(keys) + QCOLS).rename(ren)
            if keys:
                tt = tt.with_columns([pl.col(k).cast(df.schema[k]) for k in keys])
                out = out.join(tt, on=list(keys), how="left", nulls_equal=False)
            else:
                out = out.join(tt, how="cross")
        out = out.sort("_i")
        return out.select([
            pl.coalesce([pl.col(f"{c}__{lvl}") for lvl in range(len(self.LEVELS))]).cast(t).alias(c)
            for c, t in PRED_SCHEMA.items()
        ])

    def save(self, path: str | Path) -> Path:
        p = Path(path)
        p.mkdir(parents=True, exist_ok=True)
        for lvl, t in enumerate(self.tables):
            t.write_parquet(p / f"level{lvl}.parquet")
        (p / "meta.json").write_text(json.dumps({
            "version": self.VERSION, "min_n": self.min_n, "train_rows": self.train_rows,
            "levels": [list(k) for k in self.LEVELS],
        }, indent=2), encoding="utf-8")
        return p

    @classmethod
    def load(cls, path: str | Path) -> "HistoricalRecovery":
        p = Path(path)
        meta = json.loads((p / "meta.json").read_text(encoding="utf-8"))
        m = cls(min_n=meta["min_n"])
        m.train_rows = meta["train_rows"]
        m.tables = [pl.read_parquet(p / f"level{i}.parquet") for i in range(len(cls.LEVELS))]
        return m
