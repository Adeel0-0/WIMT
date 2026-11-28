"""C13/C32: train SeqNet (neural shadow), calibrate, score against carry-forward, the champion
and (optionally) an earlier SeqNet, all on the SAME test rows.

    # v1 (C13, CPU, 400k groups)
    PYTHONIOENCODING=utf-8 uv run python jobs/train_seqnet.py --features-version 2 \
        --out models/seqnet_v1 --report-name seqnet_v1 --history --max-groups 400000 --device cpu
    # v2 (C32, GPU, all train groups)
    PYTHONIOENCODING=utf-8 uv run python jobs/train_seqnet.py --features-version 2 \
        --out models/seqnet_v2 --report-name seqnet_v2 --history --max-groups 0 \
        --d 128 --max-minutes 60 --epochs 40 --compare models/seqnet_v1

Steps
 1. load v2 train (only the columns SeqNet packs; <= --max-groups whole groups, 0 = all) and calib
 2. fit SeqNet on train (device auto = cuda if available, AMP), early stopping on a calib group
    sample; the train frame is released once packed
 3. conformal-calibrate (strata horizon_bucket x freshness) on all of calib, monotone order
 4. load test; champion from models/CHAMPION.json (LgbmQuantile + its calib.json, monotone) and
    the --compare SeqNet (+ its calib.json); score all on the SAME test rows; paired bootstrap
 5. write <out>/{model.pt, meta.json, calib.json, card.json}, reports/<name>.{md,json}
"""
from __future__ import annotations

import argparse
import gc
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
from tle.models.seqnet.data import G_NUM, T_NUM, sample_groups

SORT = ["service_date", "run_id", "issue_at", "issue_seq", "issue_event", "target_seq"]
# Everything SeqNet.pack reads (+ sort/date keys); ctx_* added only when not all-null (an absent
# column packs exactly like an all-null one: value 0, missing flag 1).
PACK_COLS = sorted(set(GROUP_KEYS + SORT + [c for c in G_NUM + T_NUM if not c.startswith("ctx_")
                                           and c != "log1p_hist_n"]
                       + ["hist_n", "hour_ist", "weekday", "category", "horizon_min", "r",
                          "label_eligible", "n_reported_so_far", "d_last"]))


def _rss_mb() -> float:
    try:
        import psutil  # optional
        return psutil.Process().memory_info().rss / 2**20
    except Exception:
        return float("nan")


def _groups_sample(lf: pl.LazyFrame, max_groups: int | None, seed: int,
                   cols: list[str] | None = None) -> pl.DataFrame:
    """Collect only whole forecast groups, at most max_groups of them (deterministic)."""
    if max_groups:
        g = lf.select(GROUP_KEYS).unique().collect().sort(GROUP_KEYS)
        if g.height > max_groups:
            idx = np.sort(np.random.default_rng(seed).choice(g.height, size=max_groups, replace=False))
            lf = lf.join(g[idx].lazy(), on=GROUP_KEYS, how="semi")
    if cols is not None:
        lf = lf.select(cols)
    return lf.collect().sort(SORT)


def _champion_dir(arg: str | None) -> Path:
    if arg:
        return Path(arg)
    ptr = json.loads(Path("models/CHAMPION.json").read_text(encoding="utf-8"))
    return Path(ptr["model_dir"])


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--lake", default="data/lake")
    p.add_argument("--features-version", default="2")
    p.add_argument("--out", default="models/seqnet_v2")
    p.add_argument("--champion", default=None, help="default: model_dir in models/CHAMPION.json")
    p.add_argument("--compare", default=None, help="earlier SeqNet dir to score on the same rows")
    p.add_argument("--reports", default="reports")
    p.add_argument("--report-name", default="seqnet_v2")
    p.add_argument("--max-groups", type=int, default=0, help="0 = all train groups")
    p.add_argument("--es-groups", type=int, default=60_000)
    p.add_argument("--max-test-groups", type=int, default=None)
    p.add_argument("--epochs", type=int, default=20)
    p.add_argument("--patience", type=int, default=3)
    p.add_argument("--max-minutes", type=float, default=35.0)
    p.add_argument("--d", type=int, default=64)
    p.add_argument("--n-heads", type=int, default=4)
    p.add_argument("--n-layers", type=int, default=2)
    p.add_argument("--batch-groups", type=int, default=1024)
    p.add_argument("--lr", type=float, default=2e-3)
    p.add_argument("--device", default="auto")
    p.add_argument("--amp", default="auto")
    p.add_argument("--history", action="store_true", help="enable the own-history GRU (lake observations)")
    p.add_argument("--seed", type=int, default=0)
    a = p.parse_args(argv)

    t0 = time.time()
    lake, out, rep = Path(a.lake), Path(a.out), Path(a.reports)
    name = out.name
    lf = lambda s: load_examples(lake, version=a.features_version, splits=[s])  # noqa: E731
    have_ctx = (lf("train").select([pl.col(c).is_not_null().any() for c in CONTEXT_FEATURES])
                .collect().row(0))
    ctx_present = [c for c, ok in zip(CONTEXT_FEATURES, have_ctx) if ok]
    train = _groups_sample(lf("train"), a.max_groups or None, a.seed, cols=PACK_COLS + ctx_present)
    calib = _groups_sample(lf("calib"), None, a.seed).with_columns(horizon_bucket_expr())
    es = sample_groups(calib, a.es_groups, seed=a.seed)
    train_info = {"rows": train.height,
                  "dates": [str(train["service_date"].min()), str(train["service_date"].max())]}
    print(f"rows train={train.height:,} ({len(train.columns)} cols, {train.estimated_size('mb'):.0f} MB) "
          f"calib={calib.height:,} es={es.height:,} ctx_present={ctx_present} "
          f"load {time.time() - t0:.0f}s rss={_rss_mb():.0f}MB", flush=True)

    t_ev = 0.0
    ev_train = ev_calib = None
    if a.history:
        te = time.time()
        ev_train = load_events(lake, (train["service_date"].min(), train["service_date"].max()), train["run_id"])
        ev_calib = load_events(lake, (calib["service_date"].min(), calib["service_date"].max()),
                               calib["run_id"])
        t_ev = time.time() - te
        print(f"own-history events train={ev_train.height:,} calib={ev_calib.height:,} "
              f"in {t_ev:.0f}s", flush=True)

    tf = time.time()
    model = SeqNet(d=a.d, n_heads=a.n_heads, n_layers=a.n_layers, batch_groups=a.batch_groups,
                   lr=a.lr, epochs=a.epochs, patience=a.patience, max_minutes=a.max_minutes,
                   seed=17 + a.seed, use_history=a.history, threads=8, device=a.device, amp=a.amp)
    # train and calib runs are disjoint (different service dates): one table serves both
    both = pl.concat([ev_train, ev_calib]) if a.history else None
    del ev_train
    holder = [train]
    del train                                    # fit() drops the frame after packing
    model.fit(holder.pop(), es, events=both, log=lambda s: print(s, flush=True))
    del both
    gc.collect()
    fit_s = time.time() - tf
    print(f"fit done in {fit_s:.0f}s (best epoch {model.best_epoch}) {model.device_info} "
          f"rss={_rss_mb():.0f}MB", flush=True)

    tp = time.time()
    cal_raw = model.predict(calib, events=ev_calib)
    cal = ConformalCalibrator(strata=("horizon_bucket", "freshness")).fit(calib, cal_raw)
    del calib, cal_raw, ev_calib, es
    gc.collect()
    test = _groups_sample(lf("test"), a.max_test_groups, a.seed).with_columns(horizon_bucket_expr())
    ev_test = (load_events(lake, (test["service_date"].min(), test["service_date"].max()), test["run_id"])
               if a.history else None)
    sn_raw = model.predict(test, events=ev_test)
    sn = monotone(test, cal.widen(test, sn_raw))
    pred_s = time.time() - tp

    champ_dir = _champion_dir(a.champion)
    champ = LgbmQuantile.load(champ_dir)
    ccal = ConformalCalibrator.load(champ_dir / "calib.json")
    lg = monotone(test, ccal.widen(test, monotone(test, champ.predict(test))))
    del champ
    preds = {"carry_forward": carry_forward(test), "lgbm_q": lg}
    cmp_name = None
    if a.compare:
        cmp_dir = Path(a.compare)
        cmp_name = cmp_dir.name
        old = SeqNet.load(cmp_dir)
        ocal = ConformalCalibrator.load(cmp_dir / "calib.json")
        preds[cmp_name] = monotone(test, ocal.widen(test, old.predict(
            test, events=ev_test if old.params["use_history"] else None)))
        del old
    preds[name] = sn
    print(f"predict done ({pred_s:.0f}s)", flush=True)

    overall = score(test, preds, by=())
    by_h = score(test, preds, by=("horizon_bucket",))
    by_f = score(test, preds, by=("freshness",))
    pv_lg = paired_improvement(test, preds, base="lgbm_q", model=name, by=("horizon_bucket",))
    pv = [paired_improvement(test, preds, base="carry_forward", model=name, by=()),
          paired_improvement(test, preds, base="lgbm_q", model=name, by=())]
    if cmp_name:
        pv.append(paired_improvement(test, preds, base=cmp_name, model=name, by=()))
        pv.append(paired_improvement(test, preds, base="lgbm_q", model=cmp_name, by=()))
    pv_all = pl.concat(pv)
    cov = coverage_table(test, sn, by=("horizon_bucket",))
    cov_f = coverage_table(test, sn, by=("freshness",))
    rev = pl.concat([revision_stats(test, preds[m]).select(pl.lit(m).alias("model"), pl.all())
                     for m in preds if m != "carry_forward"])
    curve = pl.DataFrame(model.history)
    raw_test = score(test, {f"{name}_raw": sn_raw, name: sn}, by=())

    wall = time.time() - t0
    di = model.device_info
    hw = (f"{di.get('gpu')} (torch {di.get('torch')}, CUDA {di.get('cuda')}, AMP {di.get('amp')})"
          if str(di.get("device", "")).startswith("cuda") else f"CPU (torch {di.get('torch')}, 8 threads)")
    meta = {
        "title": f"SeqNet {name} (neural shadow) vs champion {champ_dir.name}",
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "data_source": "pjay-in/indian-railways-delays (NTES, CC BY 4.0), source=pjay_live",
        "features_version": a.features_version,
        "split_dates": {"train": train_info["dates"],
                        "test": [str(test["service_date"].min()), str(test["service_date"].max())]},
        "rows": {"train": train_info["rows"], "test": test.height},
        "groups": {"train": model.train_groups, "es": model.valid_groups},
        "lag_assumption_min": LAG.total_seconds() / 60,
        "ctx_features_present": ctx_present or "none (all null in this version)",
        "own_history": bool(a.history),
        "net": {k: model.params[k] for k in ("d", "n_heads", "n_layers", "batch_groups", "lr", "epochs",
                                             "patience", "max_minutes")},
        "best_epoch": model.best_epoch,
        "epochs_run": len(model.history),
        "seconds": {"fit": round(fit_s), "events": round(t_ev), "predict_calibrate": round(pred_s),
                    "wall": round(wall)},
        "hardware": hw,
        "device_info": di,
        "conformal_strata": list(cal.used_strata),
        "models": {"seqnet": name, "lgbm_q": champ_dir.name, "compare": cmp_name},
    }
    tables = {
        "Overall (test)": overall,
        "Paired MAE, overall (bootstrap by day)": pv_all,
        "By horizon (test)": by_h,
        f"{name} vs lgbm_q champion (paired, bootstrap by day)": pv_lg,
        f"{name} window coverage (nominal 80%)": cov,
        f"{name} coverage by freshness": cov_f,
        "By evidence freshness (test)": by_f,
        "Revision stats": rev,
        f"{name} raw vs calibrated (test)": raw_test,
        "Training curve (pinball on r)": curve,
    }
    rep.mkdir(parents=True, exist_ok=True)
    write_report(render_report(meta, tables), rep / f"{a.report_name}.md")
    to_json(tables, rep / f"{a.report_name}.json", meta=meta)
    model.save(out)
    cal.save(out / "calib.json")
    save_model_card(out, {"version": name, **meta, "test_overall": overall.to_dicts()})
    print(overall.select("model", "n", "mae", "coverage", "width_median", "pinball", "interval_score"))
    print(pv_all)
    print(f"done in {wall:.0f}s -> {rep / (a.report_name + '.md')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
