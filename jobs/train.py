"""C9: fit -> calibrate -> score held-out test days -> scoreboard.

    uv run python jobs/train.py --lake data/lake --features-version 1 --out models/lgbm_q

Steps
 1. load feature examples (built by tle.features.build.build_all)
 2. fit baselines + LightGBM quantiles on TRAIN (early stopping on a slice of CALIB)
 3. order stop times, conformal-calibrate on CALIB
 4. score every model on TEST with common support, by horizon, plus paired bootstrap vs
    carry-forward, coverage table and revision stats
 5. write models/<name>/{model files, calib.json, card.json} and reports/scoreboard.{md,json}
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import UTC, datetime
from pathlib import Path

import polars as pl

from tle.eval.metrics import coverage_table, paired_improvement, revision_stats, score
from tle.eval.report import render_report, to_json, write_report
from tle.features.build import load_examples
from tle.features.contract import FEATURES, FEATURES_V2, LAG, horizon_bucket_expr
from tle.models.baselines import HistoricalRecovery, carry_forward, schedule_baseline
from tle.models.calibrate import ConformalCalibrator
from tle.models.lgbm_q import LgbmQuantile
from tle.models.order import monotone
from tle.models.registry import save_model_card


def _load(lake: Path, version: str, split: str, max_rows: int | None, seed: int) -> pl.DataFrame:
    df = load_examples(lake, version=version, splits=[split]).collect()
    if max_rows and df.height > max_rows:
        df = df.sample(n=max_rows, seed=seed)
    return df.with_columns(horizon_bucket_expr())


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--lake", default="data/lake")
    p.add_argument("--features-version", default="1")
    p.add_argument("--out", default="models/lgbm_q_v1")
    p.add_argument("--reports", default="reports")
    p.add_argument("--max-train-rows", type=int, default=6_000_000)
    p.add_argument("--max-eval-rows", type=int, default=3_000_000)
    p.add_argument("--n-estimators", type=int, default=600)
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--strata", nargs="+", default=["horizon_bucket", "freshness"],
                   help="conformal strata (freshness is ignored if the features lack it)")
    p.add_argument("--report-name", default="scoreboard")
    p.add_argument("--feature-set", choices=["all", "own"], default="all",
                   help="own = own-train features only (v2 set; the ablation baseline)")
    a = p.parse_args(argv)

    t0 = time.time()
    lake, out, rep = Path(a.lake), Path(a.out), Path(a.reports)
    train = _load(lake, a.features_version, "train", a.max_train_rows, a.seed)
    calib = _load(lake, a.features_version, "calib", a.max_eval_rows, a.seed)
    test = _load(lake, a.features_version, "test", a.max_eval_rows, a.seed)
    print(f"rows train={train.height:,} calib={calib.height:,} test={test.height:,}", flush=True)

    # Early-stopping slice from calib (by day would be cleaner; rows are fine for v1).
    es = calib.sample(n=min(500_000, calib.height), seed=a.seed)

    hist = HistoricalRecovery().fit(train)
    feats = FEATURES_V2 if a.feature_set == "own" else FEATURES
    lgbm = LgbmQuantile(features=feats, n_estimators=a.n_estimators).fit(train, valid_ex=es)
    print(f"fit done {time.time() - t0:.0f}s", flush=True)

    cal = ConformalCalibrator(strata=tuple(a.strata)).fit(calib, monotone(calib, lgbm.predict(calib)))

    raw = monotone(test, lgbm.predict(test))
    preds = {
        "schedule": schedule_baseline(test),
        "carry_forward": carry_forward(test),
        "hist_recovery": hist.predict(test),
        # widen per horizon stratum can un-order q10 across stops, so re-apply ordering
        # (it only raises values, so coverage barely moves).
        "lgbm_q": monotone(test, cal.widen(test, raw)),
    }
    by_h = score(test, preds, by=("horizon_bucket",))
    overall = score(test, preds, by=())
    by_run = score(test, preds, by=("horizon_bucket",), unit="run")
    paired = paired_improvement(test, preds, base="carry_forward", model="lgbm_q", by=("horizon_bucket",))
    cov = coverage_table(test, preds["lgbm_q"], by=("horizon_bucket",))
    by_f = score(test, preds, by=("freshness",))
    cov_f = coverage_table(test, preds["lgbm_q"], by=("freshness", "horizon_bucket"))
    rev = revision_stats(test, preds["lgbm_q"])
    imp = lgbm.feature_importance()

    split_dates = {
        s: [str(df["service_date"].min()), str(df["service_date"].max())]
        for s, df in (("train", train), ("calib", calib), ("test", test))
    }
    meta = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "data_source": "pjay-in/indian-railways-delays (NTES, CC BY 4.0), source=pjay_live",
        "features_version": a.features_version,
        "split_dates": split_dates,
        "rows": {"train": train.height, "calib": calib.height, "test": test.height},
        "lag_assumption_min": LAG.total_seconds() / 60,
        "evidence": "station-reported observations only",
        "conformal_strata": list(cal.used_strata),
        "feature_set": a.feature_set,
        "models": {"lgbm_q": out.name},
    }
    tables = {
        "Overall (test)": overall, "By horizon (test)": by_h, "By horizon, per-run average": by_run,
        "LightGBM vs carry-forward (paired, bootstrap by day)": paired,
        "Window coverage (nominal 80%)": cov,
        "By evidence freshness (test)": by_f,
        "Window coverage by freshness and horizon": cov_f,
        "Revision stats": rev,
        "Feature importance (gain)": imp.head(20),
    }
    rep.mkdir(parents=True, exist_ok=True)
    write_report(render_report(meta, tables), rep / f"{a.report_name}.md")
    to_json(tables, rep / f"{a.report_name}.json")

    out.mkdir(parents=True, exist_ok=True)
    lgbm.save(out)
    hist.save(out / "hist_recovery")
    cal.save(out / "calib.json")
    save_model_card(out, {"version": out.name, **meta, "test_overall": overall.to_dicts(), "seconds": round(time.time() - t0)})
    print(json.dumps(overall.to_dicts(), indent=1, default=str))
    print(f"done in {time.time() - t0:.0f}s -> {rep / (a.report_name + '.md')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
