"""C13: train SeqNet (neural shadow), calibrate, score against carry-forward and lgbm_q_v2.

    PYTHONIOENCODING=utf-8 uv run python jobs/train_seqnet.py --features-version 2 \
        --out models/seqnet_v1 --report-name seqnet_v1 [--history]

Steps
 1. load v2 examples (train / calib / test); subsample train to <= --max-groups whole groups
 2. fit SeqNet on train, early stopping on a group sample of calib
 3. conformal-calibrate (strata horizon_bucket, freshness) on all of calib, monotone order
 4. load the champion lgbm_q_v2 (+ its calib.json, monotone) and score all models on the SAME
    test rows; paired bootstrap vs carry_forward and vs lgbm_q
 5. write models/seqnet_v1/{model.pt, meta.json, calib.json, card.json}, reports/seqnet_v1.{md,json}
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import polars as pl

from tle.eval.metrics import coverage_table, paired_improvement, revision_stats, score
from tle.eval.report import render_report, to_json, write_report
from tle.features.build import load_examples
from tle.features.contract import CONTEXT_FEATURES, LAG, horizon_bucket_expr
from tle.models.baselines import carry_forward
from tle.models.calibrate import ConformalCalibrator
from tle.models.lgbm_q import LgbmQuantile
from tle.models.order import GROUP_KEYS, monotone
from tle.models.registry import save_model_card
from tle.models.seqnet import SeqNet, load_events
from tle.models.seqnet.data import sample_groups


def _groups_sample(lf: pl.LazyFrame, max_groups: int | None, seed: int) -> pl.DataFrame:
    """Collect only whole forecast groups, at most max_groups of them (deterministic)."""
    if max_groups:
        g = lf.select(GROUP_KEYS).unique().collect().sort(GROUP_KEYS)
        if g.height > max_groups:
            idx = np.sort(np.random.default_rng(seed).choice(g.height, size=max_groups, replace=False))
            lf = lf.join(g[idx].lazy(), on=GROUP_KEYS, how="semi")
    return lf.collect().sort(["service_date", "run_id", "issue_at", "issue_seq", "issue_event", "target_seq"])


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--lake", default="data/lake")
    p.add_argument("--features-version", default="2")
    p.add_argument("--out", default="models/seqnet_v1")
    p.add_argument("--champion", default="models/lgbm_q_v2")
    p.add_argument("--reports", default="reports")
    p.add_argument("--report-name", default="seqnet_v1")
    p.add_argument("--max-groups", type=int, default=400_000)
    p.add_argument("--es-groups", type=int, default=60_000)
    p.add_argument("--max-test-groups", type=int, default=None)
    p.add_argument("--epochs", type=int, default=20)
    p.add_argument("--max-minutes", type=float, default=35.0)
    p.add_argument("--d", type=int, default=64)
    p.add_argument("--batch-groups", type=int, default=1024)
    p.add_argument("--lr", type=float, default=2e-3)
    p.add_argument("--history", action="store_true", help="enable the own-history GRU (lake observations)")
    p.add_argument("--seed", type=int, default=0)
    a = p.parse_args(argv)

    t0 = time.time()
    lake, out, rep = Path(a.lake), Path(a.out), Path(a.reports)
    lf = lambda s: load_examples(lake, version=a.features_version, splits=[s])  # noqa: E731
    train = _groups_sample(lf("train"), a.max_groups, a.seed)
    calib = _groups_sample(lf("calib"), None, a.seed).with_columns(horizon_bucket_expr())
    test = _groups_sample(lf("test"), a.max_test_groups, a.seed).with_columns(horizon_bucket_expr())
    es = sample_groups(calib, a.es_groups, seed=a.seed)
    ctx_present = [c for c in CONTEXT_FEATURES if train[c].null_count() < train.height]
    print(f"rows train={train.height:,} calib={calib.height:,} test={test.height:,} es={es.height:,} "
          f"ctx_present={ctx_present} load {time.time() - t0:.0f}s", flush=True)

    ev = {}
    t_ev = 0.0
    if a.history:
        te = time.time()
        for name, df in (("train", train), ("calib", calib), ("test", test)):
            dates = (df["service_date"].min(), df["service_date"].max())
            ev[name] = load_events(lake, dates, df["run_id"])
        ev["es"] = ev["calib"]
        t_ev = time.time() - te
        print(f"own-history events loaded in {t_ev:.0f}s: "
              + ", ".join(f"{k}={v.height:,}" for k, v in ev.items()), flush=True)

    tf = time.time()
    model = SeqNet(d=a.d, batch_groups=a.batch_groups, lr=a.lr, epochs=a.epochs,
                   max_minutes=a.max_minutes, seed=17 + a.seed, use_history=a.history, threads=8)
    # train and calib runs are disjoint (different service dates): one table serves both
    both = pl.concat([ev["train"], ev["calib"]]) if a.history else None
    model.fit(train, es, events=both, log=lambda s: print(s, flush=True))
    del both
    fit_s = time.time() - tf
    print(f"fit done in {fit_s:.0f}s (best epoch {model.best_epoch})", flush=True)

    tp = time.time()
    cal_raw = model.predict(calib, events=ev.get("calib"))
    cal = ConformalCalibrator(strata=("horizon_bucket", "freshness")).fit(calib, cal_raw)
    sn = monotone(test, cal.widen(test, model.predict(test, events=ev.get("test"))))
    pred_s = time.time() - tp

    champ = LgbmQuantile.load(a.champion)
    ccal = ConformalCalibrator.load(Path(a.champion) / "calib.json")
    lg = monotone(test, ccal.widen(test, monotone(test, champ.predict(test))))
    preds = {"carry_forward": carry_forward(test), "lgbm_q": lg, "seqnet": sn}
    print(f"predict done ({pred_s:.0f}s)", flush=True)

    overall = score(test, preds, by=())
    by_h = score(test, preds, by=("horizon_bucket",))
    by_f = score(test, preds, by=("freshness",))
    pv_cf = paired_improvement(test, preds, base="carry_forward", model="seqnet", by=("horizon_bucket",))
    pv_lg = paired_improvement(test, preds, base="lgbm_q", model="seqnet", by=("horizon_bucket",))
    pv_all = pl.concat([paired_improvement(test, preds, base="carry_forward", model="seqnet", by=()),
                        paired_improvement(test, preds, base="lgbm_q", model="seqnet", by=())])
    cov = coverage_table(test, sn, by=("horizon_bucket",))
    cov_f = coverage_table(test, sn, by=("freshness",))
    rev = pl.concat([revision_stats(test, lg).select(pl.lit("lgbm_q").alias("model"), pl.all()),
                     revision_stats(test, sn).select(pl.lit("seqnet").alias("model"), pl.all())])
    curve = pl.DataFrame(model.history)
    raw_test = score(test, {"seqnet_raw": model.predict(test, events=ev.get("test")), "seqnet": sn}, by=())

    wall = time.time() - t0
    meta = {
        "title": "SeqNet v1 (neural shadow) vs LightGBM champion",
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "data_source": "pjay-in/indian-railways-delays (NTES, CC BY 4.0), source=pjay_live",
        "features_version": a.features_version,
        "split_dates": {s: [str(df["service_date"].min()), str(df["service_date"].max())]
                        for s, df in (("train", train), ("calib", calib), ("test", test))},
        "rows": {"train": train.height, "calib": calib.height, "test": test.height, "es": es.height},
        "groups": {"train": model.train_groups, "es": model.valid_groups},
        "lag_assumption_min": LAG.total_seconds() / 60,
        "ctx_features_present": ctx_present or "none (all null in this version)",
        "own_history": bool(a.history),
        "net": {k: model.params[k] for k in ("d", "n_heads", "n_layers", "batch_groups", "lr", "epochs")},
        "best_epoch": model.best_epoch,
        "seconds": {"fit": round(fit_s), "events": round(t_ev), "predict_calibrate": round(pred_s),
                    "wall": round(wall)},
        "hardware": "CPU only (torch CPU build, 8 threads)",
        "conformal_strata": list(cal.used_strata),
        "models": {"seqnet": out.name, "lgbm_q": Path(a.champion).name},
    }
    tables = {
        "Overall (test)": overall,
        "Paired MAE, overall (bootstrap by day)": pv_all,
        "By horizon (test)": by_h,
        "SeqNet vs carry-forward (paired, bootstrap by day)": pv_cf,
        "SeqNet vs lgbm_q (paired, bootstrap by day)": pv_lg,
        "SeqNet window coverage (nominal 80%)": cov,
        "SeqNet coverage by freshness": cov_f,
        "By evidence freshness (test)": by_f,
        "Revision stats": rev,
        "SeqNet raw vs calibrated (test)": raw_test,
        "Training curve (pinball on r)": curve,
    }
    rep.mkdir(parents=True, exist_ok=True)
    write_report(render_report(meta, tables), rep / f"{a.report_name}.md")
    to_json(tables, rep / f"{a.report_name}.json", meta=meta)
    model.save(out)
    cal.save(out / "calib.json")
    save_model_card(out, {"version": out.name, **meta, "test_overall": overall.to_dicts()})
    print(overall.select("model", "n", "mae", "coverage", "width_median", "pinball", "interval_score"))
    print(pv_all)
    print(f"done in {wall:.0f}s -> {rep / (a.report_name + '.md')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
