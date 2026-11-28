"""C29: does the 2025 archive (pjay_2025) or keeping disrupted runs help the live model?

    PYTHONIOENCODING=utf-8 POLARS_MAX_THREADS=6 uv run --no-sync python jobs/archive_ablation.py

Variants (all v2 settings: lag 2 min, age_max_min 60, fresh_share 0.5, own-train features
FEATURES_V2, LightGBM DEFAULT_PARAMS, conformal strata horizon_bucket x freshness):
  A    live only (pjay_live, 20% runs, completed runs only)       = v2 recipe on relabelled lake
  B1   A's live rows + pjay_2025 archive rows (archive_evidence=True, ARCH_FRAC of runs),
       hist priors fit on live TRAIN + all archive dates, archive sample weight 1.0
  B05  same as B1, archive weight 0.5
  C    live with disrupted=True (incomplete / partially_cancelled / diverted kept up to the cut)
Every model is calibrated on LIVE calib days and scored on the SAME live test rows
(2026-11-14..11-23, completed runs, station-reported labels), paired vs A and vs carry-forward.
C and A are also compared on the disrupted-run test rows.
Writes features under <lake>/features/v=c29_* and reports/archive_ablation.{md,json}.
"""
from __future__ import annotations

import argparse
import gc
import json
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import lightgbm as lgb
import numpy as np
import polars as pl

from tle.eval.metrics import coverage_table, paired_improvement, score
from tle.eval.report import render_report, to_json, write_report
from tle.features import contract as C
from tle.features.build import (
    assign_split, build_examples, features_dir, fit_hist_multi, write_examples,
)
from tle.features.hist import Hist, fit_hist
from tle.models.baselines import carry_forward
from tle.models.calibrate import ConformalCalibrator
from tle.models.lgbm_q import ALPHAS, LgbmQuantile
from tle.models.order import monotone

SPLIT = {"train": (date(2026, 10, 8), date(2026, 11, 4)),
         "calib": (date(2026, 11, 6), date(2026, 11, 12)),
         "test": (date(2026, 11, 14), date(2026, 11, 23))}
ARCH_DATES = (date(2025, 2, 8), date(2026, 2, 7))
KEYS = ["run_id", "issue_at", "issue_seq", "issue_event", "target_seq"]


class WeightedLgbmQuantile(LgbmQuantile):
    """LgbmQuantile.fit with an optional per-row weight column `_w` (else identical)."""

    def fit(self, train_ex, valid_ex=None):
        t0 = time.perf_counter()
        tr = self._label_rows(train_ex)
        self._learn_cat_maps(tr)
        X = self._matrix(tr)
        y = tr.get_column("r").cast(pl.Float32).to_numpy()
        w = tr.get_column("_w").cast(pl.Float32).to_numpy() if "_w" in tr.columns else None
        self.train_rows = tr.height
        del tr
        ds_params = {k: self.params[k] for k in ("max_bin", "min_data_in_leaf", "verbose", "num_threads")
                     if k in self.params}
        dtrain = lgb.Dataset(X, label=y, weight=w, feature_name=self.features,
                             categorical_feature=self.cat_features, free_raw_data=True, params=ds_params)
        dtrain.construct()
        del X, y, w
        va = self._label_rows(valid_ex)
        dvalid = lgb.Dataset(self._matrix(va), label=va.get_column("r").cast(pl.Float32).to_numpy(),
                             reference=dtrain, feature_name=self.features, free_raw_data=True)
        self.valid_rows = va.height
        self.boosters = {}
        for name, alpha in ALPHAS.items():
            self.boosters[name] = lgb.train(
                self._lgb_params(alpha), dtrain, num_boost_round=int(self.params["n_estimators"]),
                valid_sets=[dvalid], valid_names=["valid"],
                callbacks=[lgb.early_stopping(int(self.params["early_stopping_rounds"]), verbose=False)])
        self.fit_seconds = time.perf_counter() - t0
        return self


def _days(lo: date, hi: date) -> list[date]:
    return [lo + timedelta(days=i) for i in range((hi - lo).days + 1)]


def build_version(lake, source, version, dates, hist, *, frac, split, log, chunk=4, **kw) -> dict:
    base = features_dir(lake, version)
    if base.exists():
        import shutil
        shutil.rmtree(base)
    hist.save(base / "_hist")
    st: dict = {}
    days = _days(*dates)
    for i in range(0, len(days), chunk):
        c = days[i:i + chunk]
        df = build_examples(lake, source, dates=(c[0], c[-1]), hist=hist, sample_runs_frac=frac, seed=0,
                            age_max_min=C.AGE_MAX_MIN, fresh_share=C.FRESH_SHARE, stats=st, **kw)
        df = assign_split(df, split) if split else df.with_columns(pl.lit("train").alias("split"))
        write_examples(df, lake, version)
        del df
    log(f"[build] {version}: {json.dumps({k: v for k, v in st.items()}, default=str)}")
    return st


_COLS = None


def _cols():
    global _COLS
    if _COLS is None:
        need = set(C.FEATURES_V2) | {"r", "label_eligible", "freshness", "split", "service_date",
                                     "train_no", "issue_station", "target_station", "sched_target_arr",
                                     *KEYS}
        _COLS = [c for c in C.EXAMPLE_SCHEMA if c in need]
    return _COLS


def load(lake, version, split, *, frac=1.0, eligible_only=False, seed=0) -> pl.DataFrame:
    """Load one split, per-file sampled (keeps RAM low)."""
    files = sorted(features_dir(lake, version).glob("service_date=*/part-0.parquet"))
    parts = []
    for f in files:
        lf = pl.scan_parquet(f).filter(pl.col("split") == split).select(_cols())
        if eligible_only:
            lf = lf.filter(pl.col("label_eligible") & pl.col("r").is_not_null())
        df = lf.collect()
        if df.height and frac < 1.0:
            df = df.sample(fraction=frac, seed=seed)
        if df.height:
            parts.append(df)
    out = pl.concat(parts) if parts else pl.DataFrame(schema={c: C.EXAMPLE_SCHEMA[c] for c in _cols()})
    return out.with_columns(C.horizon_bucket_expr())


def rejoin_hist(df: pl.DataFrame, hist: Hist) -> pl.DataFrame:
    """Replace hist_* with `hist`, keeping row order."""
    return hist.join(df.with_row_index("_ix")).sort("_ix").drop("_ix").select(df.columns)


THREADS = 0  # LightGBM num_threads (0 = all cores); --threads avoids oversubscription


def fit_calibrated(train, calib, n_est):
    es = calib.sample(n=min(500_000, calib.height), seed=0)
    m = WeightedLgbmQuantile(features=C.FEATURES_V2, n_estimators=n_est,
                             num_threads=THREADS).fit(train, valid_ex=es)
    cal = ConformalCalibrator(strata=("horizon_bucket", "freshness")).fit(calib, monotone(calib, m.predict(calib)))
    return m, cal


def predict(m, cal, test):
    return monotone(test, cal.widen(test, monotone(test, m.predict(test))))


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--lake", default="data/lake")
    p.add_argument("--reports", default="reports")
    p.add_argument("--live-frac", type=float, default=0.2)
    p.add_argument("--arch-frac", type=float, default=0.2)
    p.add_argument("--max-live-train", type=int, default=3_000_000)
    p.add_argument("--max-arch-train", type=int, default=3_000_000)
    p.add_argument("--n-estimators", type=int, default=600)
    p.add_argument("--skip-build", action="store_true")
    p.add_argument("--threads", type=int, default=0)
    a = p.parse_args(argv)
    global THREADS
    THREADS = a.threads
    lake, rep = Path(a.lake), Path(a.reports)
    t0 = time.time()
    logs: list[str] = []

    def log(s):
        s = f"[{time.time() - t0:6.0f}s] {s}"
        print(s, flush=True)
        logs.append(s)

    live_dates = (SPLIT["train"][0], SPLIT["test"][1])
    hist_live = fit_hist(lake, "pjay_live", SPLIT["train"])
    hist_multi = fit_hist_multi(lake, {"pjay_live": SPLIT["train"], "pjay_2025": ARCH_DATES})
    log(f"hist live ts_arr={hist_live.ts_arr.height:,} multi ts_arr={hist_multi.ts_arr.height:,}")
    build_stats = {}
    if not a.skip_build:
        build_stats["A"] = build_version(lake, "pjay_live", "c29_live", live_dates, hist_live,
                                         frac=a.live_frac, split=SPLIT, log=log)
        build_stats["C"] = build_version(lake, "pjay_live", "c29_live_disr", live_dates, hist_live,
                                         frac=a.live_frac, split=SPLIT, log=log, disrupted=True)
        build_stats["arch"] = build_version(lake, "pjay_2025", "c29_arch", ARCH_DATES, hist_multi,
                                            frac=a.arch_frac, split=None, log=log, chunk=8,
                                            archive_evidence=True)

    # ---- data (lean: per-file sampling, free frames early, cache each model's predictions)
    cache = lake / "features" / "_c29_preds"
    cache.mkdir(parents=True, exist_ok=True)

    def capped(df, n):
        return df.sample(n=n, seed=0) if df.height > n else df

    def cached(name):
        f1, f2 = cache / f"{name}.test.parquet", cache / f"{name}.disr.parquet"
        return (pl.read_parquet(f1), pl.read_parquet(f2)) if f1.exists() and f2.exists() else None

    def store(name, pt, pd_):
        pt.write_parquet(cache / f"{name}.test.parquet")
        pd_.write_parquet(cache / f"{name}.disr.parquet")

    test = load(lake, "c29_live", "test")
    test_d = load(lake, "c29_live_disr", "test").join(test.select("run_id").unique(), on="run_id", how="anti")
    log(f"test rows={test.height:,} disrupted test rows={test_d.height:,}")
    preds = {"carry_forward": carry_forward(test)}
    preds_d = {"carry_forward": carry_forward(test_d)}
    fits = {}
    fits_file = cache / "fits.json"
    if fits_file.exists():
        fits = json.loads(fits_file.read_text())

    def run(name, make_train, make_calib, test_x, test_dx):
        c = cached(name)
        if c is None:
            tr, ca = make_train(), make_calib()
            log(f"{name}: train={tr.height:,} calib={ca.height:,}")
            m, cal = fit_calibrated(tr, ca, a.n_estimators)
            fits[name] = {"train_rows": m.train_rows, "fit_s": round(m.fit_seconds)}
            del tr, ca
            gc.collect()
            c = (predict(m, cal, test_x), predict(m, cal, test_dx))
            store(name, *c)
            fits_file.write_text(json.dumps(fits))
            log(f"{name} fit {m.fit_seconds:.0f}s")
            del m, cal
            gc.collect()
        preds[name], preds_d[name] = c

    def live_train(version):
        return capped(load(lake, version, "train", eligible_only=True), a.max_live_train)

    run("A_live", lambda: live_train("c29_live"), lambda: load(lake, "c29_live", "calib"), test, test_d)
    n_files = len(list(features_dir(lake, "c29_arch").glob("service_date=*/part-0.parquet")))
    arch_frac = min(1.0, 1.15 * a.max_arch_train / max(1, build_stats.get("arch", {}).get("rows", 20_800_000)))
    test_b, test_db = rejoin_hist(test, hist_multi), rejoin_hist(test_d, hist_multi)
    for w, name in ((1.0, "B1_live+arch_w1"), (0.5, "B05_live+arch_w0.5")):
        def make_b(w=w):
            live_b = rejoin_hist(live_train("c29_live"), hist_multi).with_columns(pl.lit(1.0).alias("_w"))
            arch = capped(load(lake, "c29_arch", "train", eligible_only=True, frac=arch_frac), a.max_arch_train)
            fits.setdefault("_arch_rows", arch.height)
            out = pl.concat([live_b, arch.select(live_b.columns[:-1]).with_columns(pl.lit(w).alias("_w"))])
            del live_b, arch
            return out
        run(name, make_b, lambda: rejoin_hist(load(lake, "c29_live", "calib"), hist_multi), test_b, test_db)
        fits[name]["arch_weight"] = w
    del test_b, test_db
    gc.collect()
    run("C_live_disrupted", lambda: live_train("c29_live_disr"), lambda: load(lake, "c29_live_disr", "calib"),
        test, test_d)
    n_arch_all = build_stats.get("arch", {}).get("rows")
    log(f"archive files={n_files}, sample frac per file={arch_frac:.3f}")

    # ---- scoring
    models = [k for k in preds if k != "carry_forward"]
    tables = {
        "Overall (live test, common support)": score(test, preds, by=()),
        "By horizon": score(test, preds, by=("horizon_bucket",)),
        "By freshness": score(test, preds, by=("freshness",)),
    }
    pv = [paired_improvement(test, preds, base="A_live", model=mm, by=()) for mm in models if mm != "A_live"]
    tables["Paired vs A_live (bootstrap by day)"] = pl.concat(pv)
    pvf = [paired_improvement(test, preds, base="A_live", model=mm, by=("freshness",))
           for mm in models if mm != "A_live"]
    tables["Paired vs A_live by freshness"] = pl.concat(pvf)
    tables["Paired vs carry_forward"] = pl.concat(
        [paired_improvement(test, preds, base="carry_forward", model=mm, by=()) for mm in models])
    tables["Coverage by freshness (nominal 80%)"] = pl.concat(
        [coverage_table(test, preds[mm], by=("freshness",)).with_columns(pl.lit(mm).alias("model"))
         for mm in models]).select("model", pl.exclude("model"))
    tables["Coverage by freshness x horizon"] = pl.concat(
        [coverage_table(test, preds[mm], by=("freshness", "horizon_bucket")).with_columns(pl.lit(mm).alias("model"))
         for mm in models]).select("model", pl.exclude("model"))
    if test_d.height:
        tables["Disrupted-run test rows (incomplete/partially_cancelled/diverted, pre-cut)"] = score(
            test_d, preds_d, by=())
        tables["Disrupted rows: C vs A (paired)"] = paired_improvement(
            test_d, preds_d, base="A_live", model="C_live_disrupted", by=())
    meta = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "split": {k: [str(v[0]), str(v[1])] for k, v in SPLIT.items()},
        "archive_dates": [str(d) for d in ARCH_DATES],
        "live_run_frac": a.live_frac, "archive_run_frac": a.arch_frac,
        "max_live_train": a.max_live_train, "max_arch_train": a.max_arch_train,
        "archive_eligible_rows_built": n_arch_all,
        "features": "FEATURES_V2 (own-train)", "n_estimators": a.n_estimators,
        "fits": fits, "build_stats": build_stats, "seconds": round(time.time() - t0),
    }
    rep.mkdir(parents=True, exist_ok=True)
    write_report(render_report(meta, tables), rep / "archive_ablation_tables.md")
    to_json(tables, rep / "archive_ablation.json", meta=meta)
    (rep / "archive_ablation.log").write_text("\n".join(logs), encoding="utf-8")
    log(f"done -> {rep / 'archive_ablation_tables.md'}")
    print(tables["Overall (live test, common support)"])
    print(tables["Paired vs A_live (bootstrap by day)"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
