"""Model issuing for the serving engine (card C15).

Features are computed with the SAME functions the training-set builder uses
(tle.features.build: issue_frame, target_frame, issue_targets, forecast_features, Hist.join),
then LightGBM quantiles -> monotone -> conformal widen (freshness stratum) -> monotone,
exactly the order used to score the champion in jobs/train.py.

A "pick" is (run_id, evidence row index, issue_at, max_target_seq|None): one forecast issued at
`issue_at` from that evidence row, for the run's later stops within the model range.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import numpy as np
import polars as pl

from tle.features import contract as FC
from tle.features.build import forecast_features, issue_frame, issue_targets, target_frame
from tle.features.hist import Hist
from tle.models.calibrate import ConformalCalibrator
from tle.models.lgbm_q import LgbmQuantile
from tle.models.order import monotone
from tle.serve.state import LakeState, to_utc

_EV_COLS = ["run_id", "seq", "event", "occurred_at", "station", "sched_arr", "sched_dep",
            "d_last", "d_prev", "d_trend", "n_reported_so_far", "sched_issue", "dwell_over_min",
            "stops_total", "last_seq", "train_no", "category", "service_date"]


class Issuer:
    def __init__(self, model_dir: Path, hist_dir: Path):
        model_dir = Path(model_dir)
        self.model = LgbmQuantile.load(model_dir)
        self.calib = ConformalCalibrator.load(model_dir / "calib.json")
        self.card = json.loads((model_dir / "card.json").read_text(encoding="utf-8"))
        self.model_name = self.card.get("version", model_dir.name)
        hist = Hist.load(hist_dir)
        # Partition per train so each request joins against a tiny Hist (same Hist.join code).
        self._ts_arr = hist.ts_arr.partition_by("train_no", as_dict=True)
        self._ts_any = hist.ts_any.partition_by("train_no", as_dict=True)
        self._st_arr = hist.st_arr
        self._empty_arr = hist.ts_arr.clear()
        self._empty_any = hist.ts_any.clear()
        q50 = self.model.boosters["q50"]
        self._q50_iter = q50.best_iteration if q50.best_iteration and q50.best_iteration > 0 else None

    def _hist_for(self, trains: list[str]) -> Hist:
        arr = [self._ts_arr[(t,)] for t in trains if (t,) in self._ts_arr]
        any_ = [self._ts_any[(t,)] for t in trains if (t,) in self._ts_any]
        return Hist(ts_arr=pl.concat(arr) if arr else self._empty_arr,
                    ts_any=pl.concat(any_) if any_ else self._empty_any,
                    st_arr=self._st_arr)

    # ------------------------------------------------------------------ features
    def features(self, state: LakeState, picks: list[tuple[str, int, datetime, int | None]]) -> pl.DataFrame:
        """Feature rows (one per pick x target in model range), with `_pick` = index into picks."""
        if not picks:
            return pl.DataFrame()
        idx = [p[1] for p in picks]
        ev = state.ev[idx].select(_EV_COLS).with_columns(
            pl.Series("issue_at", [to_utc(p[2]) for p in picks], dtype=FC.UTC_TS),
            pl.Series("_pick", list(range(len(picks))), dtype=pl.Int32),
            pl.Series("_max_seq", [p[3] for p in picks], dtype=pl.Int32),
        ).with_columns(
            ((pl.col("issue_at") - pl.col("occurred_at")).dt.total_milliseconds().cast(pl.Float64)
             / 60000.0).cast(pl.Float32).alias("evidence_age_min"),
        ).filter(pl.col("seq") < pl.col("last_seq"))
        if ev.height == 0:
            return pl.DataFrame()
        runs = list(dict.fromkeys(p[0] for p in picks))
        rows = np.concatenate([np.arange(s, s + n) for s, n in (state.sched_range(r) for r in runs)])
        targets = target_frame(state.sched[rows])
        issue = issue_frame(ev).with_columns(ev["_pick"], ev["_max_seq"])
        ex = issue_targets(issue, targets)
        ex = ex.filter(pl.col("_max_seq").is_null() | (pl.col("target_seq") <= pl.col("_max_seq")))
        if ex.height == 0:
            return ex
        ex = forecast_features(ex)
        ex = self._hist_for(ex["train_no"].unique().to_list()).join(ex)
        missing = [c for c in FC.NUM_FEATURES if c not in ex.columns]
        if missing:   # context (ctx_*) features are not used by the v2 champion
            ex = ex.with_columns(pl.lit(None, dtype=FC.NUM_FEATURES[c]).alias(c) for c in missing)
        return ex.with_columns(pl.col(c).cast(t) for c, t in FC.NUM_FEATURES.items())

    # ------------------------------------------------------------------ predict
    def predict(self, ex: pl.DataFrame) -> pl.DataFrame:
        """ex + q10/q50/q90 (minutes of residual r, final: monotone -> widen -> monotone)."""
        if ex.height == 0:
            return ex
        raw = monotone(ex, self.model.predict(ex))
        q = monotone(ex, self.calib.widen(ex, raw))
        return ex.with_columns(q["q10"], q["q50"], q["q90"])

    def issue(self, state: LakeState, picks) -> pl.DataFrame:
        return self.predict(self.features(state, picks))

    def contributions(self, ex: pl.DataFrame) -> tuple[np.ndarray, list[str]]:
        """LightGBM pred_contrib of the q50 booster: (n, n_features + 1) incl. bias; names."""
        X = self.model._matrix(ex)
        C = self.model.boosters["q50"].predict(X, num_iteration=self._q50_iter, pred_contrib=True)
        return np.asarray(C), list(self.model.features)
