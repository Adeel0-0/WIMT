"""Stress test: how do forecasts hold up when the latest evidence is A minutes old?

For each age A, test-split examples are rebuilt with issue_at = occurred_at + A and no
newer evidence. That models both reporting lag and a feed outage of A minutes. The model
trained at A = 2 min is scored unchanged (it has no evidence-age input in v1).

Targets the train already reached before issue_at are removed from scoring (in a real
outage they'd show as "awaiting confirmation"), and their share is reported.

    uv run python jobs/lag_stress.py --ages 0 2 5 10 20 30
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import date, timedelta
from pathlib import Path

import polars as pl

from tle.eval.metrics import score
from tle.eval.report import table_to_markdown
from tle.features.build import build_examples, features_dir
from tle.features.contract import horizon_bucket_expr
from tle.features.hist import Hist
from tle.models.baselines import HistoricalRecovery, carry_forward
from tle.models.calibrate import ConformalCalibrator
from tle.models.lgbm_q import LgbmQuantile
from tle.models.order import monotone


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--lake", default="data/lake")
    p.add_argument("--source", default="pjay_live")
    p.add_argument("--model", default="models/lgbm_q_v1")
    p.add_argument("--features-version", default="1")
    p.add_argument("--ages", type=float, nargs="+", default=[0, 2, 5, 10, 20, 30])
    p.add_argument("--sample-runs-frac", type=float, default=0.2)
    p.add_argument("--out", default="reports/lag_stress.md")
    a = p.parse_args(argv)

    lake, mdir = Path(a.lake), Path(a.model)
    card = json.loads((mdir / "card.json").read_text(encoding="utf-8"))
    lo, hi = (date.fromisoformat(d) for d in card["split_dates"]["test"])
    hist = Hist.load(features_dir(lake, a.features_version) / "_hist")
    lgbm = LgbmQuantile.load(mdir)
    cal = ConformalCalibrator.load(mdir / "calib.json")
    hrec = HistoricalRecovery.load(mdir / "hist_recovery")

    rows, by_h = [], []
    for age in a.ages:
        t0 = time.time()
        ex = build_examples(lake, a.source, dates=(lo, hi), hist=hist,
                            lag=timedelta(minutes=age), sample_runs_frac=a.sample_runs_frac, seed=0)
        ex = ex.with_columns(horizon_bucket_expr())
        act = pl.col("sched_target_arr") + pl.duration(minutes=pl.col("y_arr_delay"))
        reached = ex.select((pl.col("label_eligible") & (act <= pl.col("issue_at"))).sum()).item()
        n_elig = ex.select(pl.col("label_eligible").sum()).item()
        ex = ex.filter(~(pl.col("label_eligible") & (act <= pl.col("issue_at"))).fill_null(False))
        preds = {
            "carry_forward": carry_forward(ex),
            "hist_recovery": hrec.predict(ex),
            "lgbm_q": monotone(ex, cal.widen(ex, monotone(ex, lgbm.predict(ex)))),
        }
        overall = score(ex, preds, by=())
        m = {r["model"]: r for r in overall.to_dicts()}
        cf, lg = m["carry_forward"], m["lgbm_q"]
        rows.append({
            "evidence_age_min": age, "n": lg["n"],
            "already_reached_share": reached / max(n_elig, 1),
            "mae_carry_forward": cf["mae"], "mae_hist_recovery": m["hist_recovery"]["mae"],
            "mae_lgbm_q": lg["mae"], "improvement_pct": 100 * (lg["mae"] - cf["mae"]) / cf["mae"],
            "coverage_lgbm_q": lg["coverage"], "width_median": lg["width_median"],
            "bias_lgbm_q": lg["bias"],
        })
        h = score(ex, {"lgbm_q": preds["lgbm_q"]}, by=("horizon_bucket",)).select(
            "horizon_bucket", "n", "mae", "coverage", "width_median").with_columns(
            pl.lit(age).alias("evidence_age_min"))
        by_h.append(h)
        print(f"age={age:>4} min  n={lg['n']:,}  CF={cf['mae']:.2f}  LGBM={lg['mae']:.2f}  "
              f"cov={lg['coverage']:.3f}  ({time.time() - t0:.0f}s)", flush=True)

    summary = pl.DataFrame(rows)
    by_h = pl.concat(by_h).sort("evidence_age_min", "horizon_bucket")
    text = "\n\n".join([
        "# Evidence-age stress test",
        f"Model `{mdir.name}` (trained with 2-min lag), test days {lo}..{hi}, "
        f"{a.sample_runs_frac:.0%} run sample. Each row rebuilds the test forecasts as if the "
        "latest report were *age* minutes old with nothing newer. Targets the train had "
        "already reached by then are excluded from scoring (share shown).",
        "## Summary", table_to_markdown(summary),
        "## LightGBM by horizon and evidence age", table_to_markdown(by_h),
    ])
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text + "\n", encoding="utf-8")
    summary.write_csv(out.with_suffix(".csv"))
    print(f"-> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
