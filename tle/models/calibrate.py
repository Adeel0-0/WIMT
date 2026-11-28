"""Split-conformal (CQR) widening of the q10..q90 band (target nominal coverage 1 - alpha).

Score on calibration rows:  s = max(q10 - r, r - q90).
Per stratum (default: horizon_bucket, plus any extra strata columns present in the frame)
q_hat = the ceil((n+1)(1-alpha))-th smallest score (finite-sample split-conformal quantile).
Strata with n < min_n use the pooled q_hat; an unseen stratum at widen time also uses pooled.
If ceil((n+1)(1-alpha)) > n (tiny calibration set) the max score is used (documented limit).
q_hat may be negative (band was too wide -> it is narrowed). q50 is never changed; the result is
clamped so q10 <= q50 <= q90.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import polars as pl

from tle.features.contract import PRED_SCHEMA, horizon_bucket_expr

VERSION = "conformal_cqr/1"
_SEP = "\x1f"


def conformal_quantile(scores: np.ndarray, alpha: float) -> float:
    s = np.sort(np.asarray(scores, dtype=np.float64))
    n = s.size
    if n == 0:
        return 0.0
    k = math.ceil((n + 1) * (1.0 - alpha))
    return float(s[min(k, n) - 1])


class ConformalCalibrator:
    def __init__(self, alpha: float = 0.2, strata: tuple[str, ...] | list[str] = ("horizon_bucket",),
                 min_n: int = 200):
        self.alpha = float(alpha)
        self.strata = tuple(strata)
        self.min_n = int(min_n)
        self.used_strata: list[str] = []
        self.q_hat: dict[str, float] = {}
        self.n: dict[str, int] = {}
        self.pooled_q_hat = 0.0
        self.pooled_n = 0

    def _strata_frame(self, ex: pl.DataFrame, cols: list[str]) -> pl.DataFrame:
        exprs = []
        for c in cols:
            if c == "horizon_bucket" and "horizon_bucket" not in ex.columns:
                exprs.append(horizon_bucket_expr())
            else:
                exprs.append(pl.col(c).cast(pl.Utf8).fill_null("<null>").alias(c))
        if not exprs:
            return pl.DataFrame({"_key": [""] * ex.height})
        return ex.select(exprs).select(pl.concat_str(cols, separator=_SEP).alias("_key"))

    def fit(self, calib_ex: pl.DataFrame, calib_pred: pl.DataFrame) -> "ConformalCalibrator":
        if calib_ex.height != calib_pred.height:
            raise ValueError("calib_ex and calib_pred row counts differ")
        # Optional strata are used only if present (horizon_bucket is always derivable).
        self.used_strata = [c for c in self.strata if c == "horizon_bucket" or c in calib_ex.columns]
        keys = self._strata_frame(calib_ex, self.used_strata)
        df = pl.concat([keys, calib_ex.select("r", "label_eligible"), calib_pred.select("q10", "q90")],
                       how="horizontal")
        df = df.filter(pl.col("label_eligible").fill_null(False) & pl.col("r").is_not_null()
                       & pl.col("r").is_not_nan() & pl.col("q10").is_not_null() & pl.col("q90").is_not_null())
        df = df.with_columns(pl.max_horizontal(pl.col("q10") - pl.col("r"),
                                               pl.col("r") - pl.col("q90")).cast(pl.Float64).alias("_s"))
        if df.height == 0:
            raise ValueError("ConformalCalibrator.fit: no eligible calibration rows")
        self.pooled_n = df.height
        self.pooled_q_hat = conformal_quantile(df.get_column("_s").to_numpy(), self.alpha)
        self.q_hat, self.n = {}, {}
        for (key,), g in df.group_by(["_key"]):
            n = g.height
            self.n[key] = n
            if n >= self.min_n:
                self.q_hat[key] = conformal_quantile(g.get_column("_s").to_numpy(), self.alpha)
        return self

    def q_hat_for(self, ex: pl.DataFrame) -> np.ndarray:
        keys = self._strata_frame(ex, self.used_strata).get_column("_key")
        return keys.replace_strict(list(self.q_hat), list(self.q_hat.values()),
                                   default=self.pooled_q_hat, return_dtype=pl.Float64).to_numpy()

    def widen(self, ex: pl.DataFrame, pred: pl.DataFrame) -> pl.DataFrame:
        if ex.height != pred.height:
            raise ValueError("ex and pred row counts differ")
        qh = pl.Series("_qh", self.q_hat_for(ex))
        df = pred.select("q10", "q50", "q90").with_columns(qh)
        q10 = pl.col("q10").cast(pl.Float64) - pl.col("_qh")
        q90 = pl.col("q90").cast(pl.Float64) + pl.col("_qh")
        q50 = pl.col("q50").cast(pl.Float64)
        return df.select([
            pl.min_horizontal(q10, q50).cast(PRED_SCHEMA["q10"]).alias("q10"),
            q50.cast(PRED_SCHEMA["q50"]).alias("q50"),
            pl.max_horizontal(q90, q50).cast(PRED_SCHEMA["q90"]).alias("q90"),
        ])

    def to_dict(self) -> dict:
        return {"version": VERSION, "alpha": self.alpha, "strata": list(self.strata),
                "used_strata": self.used_strata, "min_n": self.min_n,
                "pooled_q_hat": self.pooled_q_hat, "pooled_n": self.pooled_n,
                "q_hat": {k.replace(_SEP, "|"): v for k, v in self.q_hat.items()},
                "n": {k.replace(_SEP, "|"): v for k, v in self.n.items()}}

    def save(self, path: str | Path) -> Path:
        p = Path(path)
        if p.suffix != ".json":
            p.mkdir(parents=True, exist_ok=True)
            p = p / "conformal.json"
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
        d = self.to_dict()
        d["q_hat_raw"] = [[k.split(_SEP), v] for k, v in self.q_hat.items()]
        d["n_raw"] = [[k.split(_SEP), v] for k, v in self.n.items()]
        p.write_text(json.dumps(d, indent=2), encoding="utf-8")
        return p

    @classmethod
    def load(cls, path: str | Path) -> "ConformalCalibrator":
        p = Path(path)
        if p.is_dir():
            p = p / "conformal.json"
        d = json.loads(p.read_text(encoding="utf-8"))
        c = cls(alpha=d["alpha"], strata=tuple(d["strata"]), min_n=d["min_n"])
        c.used_strata = d["used_strata"]
        c.pooled_q_hat, c.pooled_n = d["pooled_q_hat"], d["pooled_n"]
        c.q_hat = {_SEP.join(k): v for k, v in d["q_hat_raw"]}
        c.n = {_SEP.join(k): v for k, v in d["n_raw"]}
        return c
