"""C25: rolling retrain + promotion gate.

    PYTHONIOENCODING=utf-8 POLARS_MAX_THREADS=6 uv run python jobs/retrain.py [--dry-run]

 1. complete days = trimmed first day .. (last pjay_live file date - 2)
 2. chronological split, 1-day gaps: newest --test-days (7) = holdout, previous --calib-days (7)
    = calib, the rest = train
 3. features with EXACTLY the v2 settings (20% runs, seed 0, age U[0,60] half the time); hist
    priors re-fit on the new train split -> data/lake/features/v=2r<YYYYMMDD>/
 4. candidate LgbmQuantile (own-train features, same params as jobs/train.py) + conformal
    calibration (horizon_bucket x freshness) + monotone ordering
 5. champion (models/CHAMPION.json) scored on the SAME holdout rows with its OWN frozen hist priors
 6. gate (tle.ops.promote.gate): paired MAE delta CI upper bound < 0 at 15-30 and 30-60 min AND
    candidate coverage in [75%, 85%] in every freshness tier
 7. PROMOTE -> models/lgbm_q_r<YYYYMMDD>/ (+ card, hist copy) and CHAMPION.json updated;
    otherwise the champion stays. The decision is always written to reports/retrain_<ts>.md.
--dry-run evaluates everything but never writes a model or touches CHAMPION.json.
Takes ~10+ min on the full lake (feature build + 6M-row fit).
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def rolling_split(dmin: date, last: date, test_days: int = 7, calib_days: int = 7,
                  gap: int = 1) -> dict[str, tuple[date, date]]:
    te = (last - timedelta(days=test_days - 1), last)
    ca_hi = te[0] - timedelta(days=gap + 1)
    ca = (ca_hi - timedelta(days=calib_days - 1), ca_hi)
    tr = (dmin, ca[0] - timedelta(days=gap + 1))
    if tr[1] < tr[0]:
        raise ValueError(f"not enough days for a rolling split: {dmin}..{last}")
    return {"train": tr, "calib": ca, "test": te}


def main(argv: list[str] | None = None) -> int:
    from tle.eval.metrics import coverage_table, paired_improvement, score
    from tle.eval.report import render_report, to_json, write_report
    from tle.features import contract as C
    from tle.features.build import assign_split, build_examples, load_examples, trim_dates, write_examples
    from tle.features.hist import Hist, fit_hist
    from tle.models.baselines import HistoricalRecovery, carry_forward
    from tle.models.calibrate import ConformalCalibrator
    from tle.models.lgbm_q import LgbmQuantile
    from tle.models.order import monotone
    from tle.models.registry import save_model_card
    from tle.ops.promote import champion_dir, gate, write_champion
    from tle.ops.prospective import V2_SETTINGS, complete_through
    from tle.ops.sync import last_file_date

    p = argparse.ArgumentParser()
    p.add_argument("--lake", default="data/lake")
    p.add_argument("--source", default="pjay_live")
    p.add_argument("--models", default="models")
    p.add_argument("--reports", default="reports")
    p.add_argument("--test-days", type=int, default=7)
    p.add_argument("--calib-days", type=int, default=7)
    p.add_argument("--max-train-rows", type=int, default=6_000_000)
    p.add_argument("--max-eval-rows", type=int, default=3_000_000)
    p.add_argument("--n-estimators", type=int, default=600)
    p.add_argument("--chunk-days", type=int, default=4)
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--dry-run", action="store_true")
    a = p.parse_args(argv)

    t0 = time.time()
    now = datetime.now(UTC)
    tag = now.strftime("%Y%m%d")
    lake, models, rep = Path(a.lake), Path(a.models), Path(a.reports)
    fv = f"2r{tag}"
    log = lambda s: print(f"{datetime.now(UTC).strftime('%H:%M:%S')} {s}", flush=True)  # noqa: E731

    dmin, _ = trim_dates(lake, a.source)
    last = complete_through(last_file_date(lake, a.source))
    split = rolling_split(dmin, last, a.test_days, a.calib_days)
    log(f"split {json.dumps({k: [str(x) for x in v] for k, v in split.items()})} features v={fv}")

    # ---- features (hist re-fit on the new train split); holdout kept hist-free for the champion
    hist_new = fit_hist(lake, a.source, split["train"])
    fdir = lake / "features" / f"v={fv}"
    if fdir.exists():
        shutil.rmtree(fdir)
    hist_new.save(fdir / "_hist")
    days = [dmin + timedelta(days=i) for i in range((last - dmin).days + 1)]
    test_base = []
    for i in range(0, len(days), a.chunk_days):
        ch = days[i:i + a.chunk_days]
        df = build_examples(lake, a.source, dates=(ch[0], ch[-1]), hist=None, lag=C.LAG,
                            sample_runs_frac=V2_SETTINGS["sample_runs_frac"], seed=V2_SETTINGS["seed"],
                            age_max_min=V2_SETTINGS["age_max_min"], fresh_share=V2_SETTINGS["fresh_share"])
        df = assign_split(df, split)
        write_examples(C.conform_examples(hist_new.join(df)), lake, fv)
        test_base.append(df.filter(pl.col("split") == "test"))
        log(f"features {ch[0]}..{ch[-1]}: {df.height:,} rows")
    base = pl.concat(test_base).with_row_index("_i")
    if a.max_eval_rows and base.height > a.max_eval_rows:
        base = base.sample(n=a.max_eval_rows, seed=a.seed).sort("_i")

    def with_hist(h: Hist) -> pl.DataFrame:
        return C.conform_examples(h.join(base).sort("_i")).with_columns(C.horizon_bucket_expr())

    def load(s: str, cap: int) -> pl.DataFrame:
        df = load_examples(lake, version=fv, splits=[s]).collect()
        if cap and df.height > cap:
            df = df.sample(n=cap, seed=a.seed)
        return df.with_columns(C.horizon_bucket_expr())

    train, calib = load("train", a.max_train_rows), load("calib", a.max_eval_rows)
    log(f"rows train={train.height:,} calib={calib.height:,} holdout={base.height:,}")

    # ---- candidate (same recipe/params as jobs/train.py, own-train features)
    es = calib.sample(n=min(500_000, calib.height), seed=a.seed)
    hr = HistoricalRecovery().fit(train)
    cand = LgbmQuantile(features=C.FEATURES_V2, n_estimators=a.n_estimators).fit(train, valid_ex=es)
    cal = ConformalCalibrator(strata=("horizon_bucket", "freshness")).fit(calib, monotone(calib, cand.predict(calib)))
    del train
    log(f"candidate fitted ({time.time() - t0:.0f}s)")

    # ---- champion on the same holdout rows, its own frozen priors
    cdir = champion_dir(models)
    ccard = json.loads((cdir / "card.json").read_text(encoding="utf-8"))
    cname = ccard.get("version") or cdir.name
    champ = LgbmQuantile.load(cdir)
    ccal = ConformalCalibrator.load(cdir / "calib.json")
    chist = Hist.load(lake / "features" / f"v={ccard.get('features_version', '2')}" / "_hist")
    test_c, test_ch = with_hist(hist_new), with_hist(chist)
    preds = {
        "carry_forward": carry_forward(test_c),
        cname: monotone(test_ch, ccal.widen(test_ch, monotone(test_ch, champ.predict(test_ch)))),
        "candidate": monotone(test_c, cal.widen(test_c, monotone(test_c, cand.predict(test_c)))),
    }
    overall = score(test_c, preds, by=())
    by_h = score(test_c, preds, by=("horizon_bucket",))
    paired = paired_improvement(test_c, preds, base=cname, model="candidate", by=("horizon_bucket",))
    paired_all = paired_improvement(test_c, preds, base=cname, model="candidate", by=())
    cov_f = coverage_table(test_c, preds["candidate"], by=("freshness",))
    cov_champ = coverage_table(test_c, preds[cname], by=("freshness",))
    dec = gate(paired.to_dicts(), cov_f.to_dicts())
    promote = dec.promote and not a.dry_run
    log(f"gate: promote={dec.promote} dry_run={a.dry_run} reasons={dec.reasons}")

    new_dir = models / f"lgbm_q_r{tag}"
    meta = {
        "title": f"Rolling retrain {now.isoformat(timespec='seconds')} — "
                 f"{'PROMOTED' if promote else ('would PROMOTE (dry-run)' if dec.promote else 'REJECTED')}",
        "generated_at": now.isoformat(timespec="seconds"),
        "data_source": "pjay-in/indian-railways-delays (NTES, CC BY 4.0), source=pjay_live",
        "splits": {k: [str(x) for x in v] for k, v in split.items()},
        "features_version": fv, "v2_settings": V2_SETTINGS,
        "champion": f"{cname} ({cdir.as_posix()}, frozen hist)",
        "candidate": new_dir.as_posix() if promote else "not saved",
        "gate": "paired MAE delta CI upper < 0 at 15-30 and 30-60; coverage 75-85% per freshness tier",
        "decision": "; ".join(dec.reasons), "dry_run": a.dry_run,
        "seconds": round(time.time() - t0),
    }
    tables = {"Overall (holdout)": overall, "By horizon (holdout)": by_h,
              "Candidate vs champion (paired, bootstrap by day)": pl.concat([paired_all, paired], how="diagonal_relaxed"),
              "Candidate coverage by freshness": cov_f, "Champion coverage by freshness": cov_champ}
    ts = now.strftime("%Y%m%dT%H%M%S")
    rep.mkdir(parents=True, exist_ok=True)
    write_report(render_report(meta, tables), rep / f"retrain_{ts}.md")
    to_json(tables, rep / f"retrain_{ts}.json", meta={**meta, "checks": dec.checks})

    if promote:
        new_dir.mkdir(parents=True, exist_ok=True)
        cand.save(new_dir)
        hr.save(new_dir / "hist_recovery")
        cal.save(new_dir / "calib.json")
        hist_new.save(new_dir / "hist")
        save_model_card(new_dir, {"version": new_dir.name, **{k: meta[k] for k in ("generated_at", "data_source")},
                                  "features_version": fv, "feature_set": "own",
                                  "split_dates": meta["splits"], "conformal_strata": list(cal.used_strata),
                                  "lag_assumption_min": C.LAG.total_seconds() / 60,
                                  "evidence": "station-reported observations only",
                                  "test_overall": overall.to_dicts(), "gate": dec.checks,
                                  "replaces": cname})
        write_champion(new_dir, {"report": f"reports/retrain_{ts}.md", "checks": dec.checks,
                                 "replaced": cname}, models)
        log(f"PROMOTED -> {new_dir} (CHAMPION.json updated)")
    log(f"done in {time.time() - t0:.0f}s -> {rep / f'retrain_{ts}.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
