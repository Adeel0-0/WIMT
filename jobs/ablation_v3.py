"""Paired ablation on the same test rows: own-train (v3_own) vs +context (v3_all)."""
from pathlib import Path

import polars as pl

from tle.eval.metrics import paired_improvement, score
from tle.eval.report import render_report, write_report
from tle.features.build import load_examples
from tle.features.contract import horizon_bucket_expr
from tle.models.calibrate import ConformalCalibrator
from tle.models.lgbm_q import LgbmQuantile
from tle.models.order import monotone

test = load_examples(Path("data/lake"), version="3", splits=["test"]).collect().with_columns(horizon_bucket_expr())
preds = {}
for name in ("own", "all"):
    d = Path(f"models/lgbm_q_v3_{name}")
    m, c = LgbmQuantile.load(d), ConformalCalibrator.load(d / "calib.json")
    preds[name] = monotone(test, c.widen(test, monotone(test, m.predict(test))))
test = test.with_columns(
    pl.when(pl.col("ctx_ahead_headway_min").is_null()).then(pl.lit("no train ahead (120m)"))
    .when(pl.col("ctx_ahead_headway_min") <= 20).then(pl.lit("train ahead <=20m"))
    .otherwise(pl.lit("train ahead >20m")).alias("ahead"),
    pl.when(pl.col("d_last") < 15).then(pl.lit("d_last <15"))
    .when(pl.col("d_last") < 60).then(pl.lit("d_last 15-60")).otherwise(pl.lit("d_last 60+")).alias("late"),
    pl.when(pl.col("ctx_net_delay_med_60m") >= 30).then(pl.lit("network median delay >=30"))
    .otherwise(pl.lit("network median delay <30")).alias("network"),
)
tables = {}
for by in (("horizon_bucket",), ("ahead",), ("late",), ("network",), ("freshness",)):
    tables[f"Paired: +context vs own-train, by {by[0]}"] = paired_improvement(
        test, preds, base="own", model="all", by=by, n_boot=200)
tables["Overall"] = score(test, preds, by=())
write_report(render_report({"comparison": "lgbm_q_v3_all (+ctx_*) vs lgbm_q_v3_own, features v3 test split"}, tables),
             Path("reports/ablation_v3.md"))
for k, v in tables.items():
    print(k); print(v.select([c for c in v.columns if c in ("horizon_bucket","ahead","late","network","freshness","n","mae_base","mae_model","delta","pct","ci_lo","ci_hi","model","mae","coverage")]))
