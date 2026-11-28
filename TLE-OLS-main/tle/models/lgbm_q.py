"""LightGBM quantile regression of the residual r (contract: tle/features/contract.py).

Three boosters (objective="quantile", alpha 0.1 / 0.5 / 0.9) share one binned lgb.Dataset.
Features = contract.FEATURES; categoricals are integer-coded with a mapping learned on train
(unknown / null -> NaN, which LightGBM treats as missing) and declared categorical.
Predictions are sorted per row so quantiles never cross.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import lightgbm as lgb
import numpy as np
import polars as pl

from tle.features.contract import CAT_FEATURES, FEATURES, NUM_FEATURES, PRED_SCHEMA

ALPHAS = {"q10": 0.1, "q50": 0.5, "q90": 0.9}
VERSION = "lgbm_quantile/1"

DEFAULT_PARAMS: dict = {
    "num_leaves": 63,
    "learning_rate": 0.05,
    "n_estimators": 600,
    "min_data_in_leaf": 200,
    "feature_fraction": 0.9,
    "bagging_fraction": 0.8,
    "bagging_freq": 1,
    "early_stopping_rounds": 50,
    "num_threads": 0,          # 0 = LightGBM default (all cores)
    "max_bin": 255,
    "seed": 17,
    "verbose": -1,
}


class LgbmQuantile:
    def __init__(self, features: list[str] | None = None, **params):
        self.features = list(features) if features is not None else list(FEATURES)
        self.cat_features = [f for f in self.features if f in CAT_FEATURES]
        self.params = {**DEFAULT_PARAMS, **params}
        self.cat_maps: dict[str, list[str]] = {}
        self.boosters: dict[str, lgb.Booster] = {}
        self.train_rows = 0
        self.valid_rows = 0
        self.fit_seconds = 0.0

    # ---------------------------------------------------------------- matrix
    def _learn_cat_maps(self, ex: pl.DataFrame) -> None:
        self.cat_maps = {}
        for c in self.cat_features:
            vals = ex.get_column(c).cast(pl.Utf8).drop_nulls().unique().sort().to_list()
            self.cat_maps[c] = vals

    def _matrix(self, ex: pl.DataFrame) -> np.ndarray:
        """float32 (n, n_features) C-contiguous; nulls / unknown categories -> NaN."""
        exprs = []
        for f in self.features:
            if f in self.cat_maps:
                vals = self.cat_maps[f]
                exprs.append(pl.col(f).cast(pl.Utf8).replace_strict(
                    vals, list(range(len(vals))), default=None, return_dtype=pl.Float32).alias(f))
            else:
                exprs.append(pl.col(f).cast(pl.Float32).alias(f))
        X = ex.select(exprs).to_numpy(order="c")
        if X.dtype != np.float32:
            X = X.astype(np.float32)
        return X

    @staticmethod
    def _label_rows(ex: pl.DataFrame) -> pl.DataFrame:
        return ex.filter(pl.col("label_eligible").fill_null(False) & pl.col("r").is_not_null()
                         & pl.col("r").is_not_nan())

    def _lgb_params(self, alpha: float) -> dict:
        p = {k: v for k, v in self.params.items() if k not in ("n_estimators", "early_stopping_rounds")}
        p.update(objective="quantile", alpha=alpha)
        return p

    # ---------------------------------------------------------------- fit
    def fit(self, train_ex: pl.DataFrame, valid_ex: pl.DataFrame | None = None) -> "LgbmQuantile":
        t0 = time.perf_counter()
        tr = self._label_rows(train_ex)
        if tr.height == 0:
            raise ValueError("LgbmQuantile.fit: no label_eligible rows with non-null r")
        self._learn_cat_maps(tr)
        X = self._matrix(tr)
        y = tr.get_column("r").cast(pl.Float32).to_numpy()
        self.train_rows = tr.height
        del tr
        ds_params = {k: self.params[k] for k in ("max_bin", "min_data_in_leaf", "verbose", "num_threads")
                     if k in self.params}
        dtrain = lgb.Dataset(X, label=y, feature_name=self.features,
                             categorical_feature=self.cat_features, free_raw_data=True,
                             params=ds_params)
        dtrain.construct()
        del X, y
        dvalid = None
        if valid_ex is not None:
            va = self._label_rows(valid_ex)
            if va.height > 0:
                dvalid = lgb.Dataset(self._matrix(va), label=va.get_column("r").cast(pl.Float32).to_numpy(),
                                     reference=dtrain, feature_name=self.features,
                                     free_raw_data=True)   # lgb.train bins it with dtrain's bin mappers
                self.valid_rows = va.height
        self.boosters = {}
        for name, alpha in ALPHAS.items():
            callbacks = []
            kw = {}
            if dvalid is not None:
                kw = {"valid_sets": [dvalid], "valid_names": ["valid"]}
                es = self.params.get("early_stopping_rounds")
                if es:
                    callbacks.append(lgb.early_stopping(int(es), verbose=False))
            self.boosters[name] = lgb.train(self._lgb_params(alpha), dtrain,
                                            num_boost_round=int(self.params["n_estimators"]),
                                            callbacks=callbacks, **kw)
        self.fit_seconds = time.perf_counter() - t0
        return self

    # ---------------------------------------------------------------- predict
    def predict(self, ex: pl.DataFrame) -> pl.DataFrame:
        if not self.boosters:
            raise RuntimeError("LgbmQuantile not fitted")
        X = self._matrix(ex)
        P = np.empty((X.shape[0], 3), dtype=np.float64)
        for j, name in enumerate(ALPHAS):
            b = self.boosters[name]
            bi = b.best_iteration if b.best_iteration and b.best_iteration > 0 else None
            P[:, j] = b.predict(X, num_iteration=bi)
        P.sort(axis=1)
        return pl.DataFrame({c: P[:, j].astype(np.float32) for j, c in enumerate(PRED_SCHEMA)},
                            schema=PRED_SCHEMA)

    def feature_importance(self, importance_type: str = "gain") -> pl.DataFrame:
        cols = {"feature": self.features}
        for name, b in self.boosters.items():
            cols[f"{importance_type}_{name}"] = b.feature_importance(importance_type=importance_type).astype(np.float64)
        df = pl.DataFrame(cols)
        num = [c for c in df.columns if c != "feature"]
        return df.with_columns(pl.mean_horizontal(num).alias(f"{importance_type}_mean")) \
                 .sort(f"{importance_type}_mean", descending=True)

    # ---------------------------------------------------------------- io
    def save(self, path: str | Path) -> Path:
        p = Path(path)
        p.mkdir(parents=True, exist_ok=True)
        best = {}
        for name, b in self.boosters.items():
            bi = b.best_iteration if b.best_iteration and b.best_iteration > 0 else None
            b.save_model(str(p / f"model_{name}.txt"), num_iteration=bi)
            best[name] = b.best_iteration or b.current_iteration()
        meta = {
            "version": VERSION, "lightgbm": lgb.__version__, "features": self.features,
            "cat_features": self.cat_features, "cat_maps": self.cat_maps, "params": self.params,
            "alphas": ALPHAS, "best_iteration": best, "train_rows": self.train_rows,
            "valid_rows": self.valid_rows, "fit_seconds": round(self.fit_seconds, 2),
        }
        (p / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        return p

    @classmethod
    def load(cls, path: str | Path) -> "LgbmQuantile":
        p = Path(path)
        meta = json.loads((p / "meta.json").read_text(encoding="utf-8"))
        m = cls(features=meta["features"], **meta["params"])
        m.cat_features = meta["cat_features"]
        m.cat_maps = meta["cat_maps"]
        m.train_rows = meta["train_rows"]
        m.valid_rows = meta.get("valid_rows", 0)
        m.boosters = {name: lgb.Booster(model_file=str(p / f"model_{name}.txt")) for name in ALPHAS}
        return m


__all__ = ["LgbmQuantile", "DEFAULT_PARAMS", "ALPHAS", "VERSION", "NUM_FEATURES"]
