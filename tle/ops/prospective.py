"""Prospective evaluation of the frozen champion on days nobody has seen (card C25).

A service date is scored when it is
  * complete: <= last pjay_live file date - 2 (runs starting that day have finished/published;
    same rule as contract.default_split), and
  * unused by the model: after the champion card's last split date (train/calib/test), and
  * not already in reports/prospective/scores.parquet.

Examples are built with EXACTLY the v2 settings (20% run sample, seed 0, evidence age
U[0, 60] half the time, frozen hist priors from data/lake/features/v=2/_hist) and written to
data/lake/features/v=2p/. Scored: champion (+ calib.json widen + monotone, as jobs/train.py),
challenger seqnet_v2 (if loadable; GPU-trained, see reports/seqnet_v2.md), carry_forward, hist_recovery, on their common rows.

Outputs (reports/prospective/):
  scores.parquet   one row per (model, eligible example on common support), appended per day
  {date}.md        that day's report
  summary.md/json  cumulative: per day + pooled (MAE, vs carry-forward %, coverage, by freshness)
"""
from __future__ import annotations

import json
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import polars as pl

from tle.features import contract as C

V2_SETTINGS = {"sample_runs_frac": 0.2, "seed": 0, "age_max_min": 60.0,
               "fresh_share": C.FRESH_SHARE, "lag_min": C.LAG.total_seconds() / 60}
FEATURES_VERSION = "2p"
OUT_DIR = Path("reports/prospective")
SCORES = "scores.parquet"
CF, HR = "carry_forward", "hist_recovery"
CHALLENGER = Path("models/seqnet_v2")


# ------------------------------------------------------------------------------- date selection
def model_used_through(card: dict) -> date:
    """Last service date the model saw in any split (train / calib / test)."""
    ends = [date.fromisoformat(v[1]) for v in (card.get("split_dates") or {}).values() if v]
    if not ends:
        raise ValueError("model card has no split_dates")
    return max(ends)


def complete_through(last_file: date) -> date:
    return last_file - timedelta(days=2)


def lake_service_dates(lake: Path, source: str = "pjay_live") -> list[date]:
    out = []
    for d in (Path(lake) / "events" / "schedule_rev").glob("service_date=*"):
        if (d / f"source={source}").exists():
            try:
                out.append(date.fromisoformat(d.name.split("=", 1)[1]))
            except ValueError:
                pass
    return sorted(out)


def scored_dates(out_dir: Path = OUT_DIR, champion: str | None = None) -> set[date]:
    p = Path(out_dir) / SCORES
    if not p.exists():
        return set()
    lf = pl.scan_parquet(p)
    if champion is not None:
        lf = lf.filter((pl.col("role") == "champion") & (pl.col("model") == champion))
    return set(lf.select("service_date").unique().collect()["service_date"].to_list())


def select_dates(available, *, used_through: date, last_file: date | None,
                 scored: set[date] = frozenset()) -> list[date]:
    if last_file is None:
        return []
    hi = complete_through(last_file)
    return sorted(d for d in set(available) if used_through < d <= hi and d not in scored)


# ------------------------------------------------------------------------------- models
class Scorer:
    """Loads the champion (+ calib, hist_recovery) and optionally the seqnet challenger."""

    def __init__(self, champion_dir: Path, challenger_dir: Path | None = CHALLENGER, log=print):
        from tle.models.baselines import HistoricalRecovery
        from tle.models.calibrate import ConformalCalibrator
        from tle.models.lgbm_q import LgbmQuantile

        self.dir = Path(champion_dir)
        self.card = json.loads((self.dir / "card.json").read_text(encoding="utf-8"))
        self.name = self.card.get("version") or self.dir.name
        self.model = LgbmQuantile.load(self.dir)
        self.calib = ConformalCalibrator.load(self.dir / "calib.json")
        hr = self.dir / "hist_recovery"
        self.hist_recovery = HistoricalRecovery.load(hr) if hr.exists() else None
        self.challenger = self.challenger_cal = None
        self.challenger_name = None
        self.challenger_history = False
        self.log = log
        if challenger_dir is not None and Path(challenger_dir).exists():
            try:
                from tle.models.seqnet import SeqNet

                cd = Path(challenger_dir)
                self.challenger = SeqNet.load(cd)
                self.challenger_cal = ConformalCalibrator.load(cd / "calib.json")
                ccard = json.loads((cd / "card.json").read_text(encoding="utf-8"))
                self.challenger_name = ccard.get("version") or cd.name
                self.challenger_history = bool(self.challenger.params.get("use_history"))
            except Exception as e:  # noqa: BLE001 — the challenger is optional
                if log:
                    log(f"[prospective] challenger not loadable: {type(e).__name__}: {e}")
                self.challenger = None

    def predict(self, ex: pl.DataFrame, lake: Path, source: str) -> tuple[dict, dict]:
        """({model: pred frame}, {model: role})."""
        from tle.models.baselines import carry_forward
        from tle.models.order import monotone

        preds = {self.name: monotone(ex, self.calib.widen(ex, monotone(ex, self.model.predict(ex))))}
        roles = {self.name: "champion"}
        if self.challenger is not None:
            try:
                events = None
                if self.challenger_history:
                    from tle.models.seqnet import load_events

                    dates = (ex["service_date"].min(), ex["service_date"].max())
                    events = load_events(lake, dates, ex["run_id"], source=source)
                raw = self.challenger.predict(ex, events=events)
                preds[self.challenger_name] = monotone(ex, self.challenger_cal.widen(ex, raw))
                roles[self.challenger_name] = "challenger"
            except Exception as e:  # noqa: BLE001
                if self.log:
                    self.log(f"[prospective] challenger predict failed: {type(e).__name__}: {e}")
        preds[CF] = carry_forward(ex)
        roles[CF] = "baseline"
        if self.hist_recovery is not None:
            preds[HR] = self.hist_recovery.predict(ex)
            roles[HR] = "baseline"
        return preds, roles


# ------------------------------------------------------------------------------- build + score
def build_day(lake: Path, source: str, d: date, hist_dir: Path, *, version: str = FEATURES_VERSION,
              stats: dict | None = None) -> pl.DataFrame:
    from tle.features.build import build_examples, write_examples
    from tle.features.hist import Hist

    hist = Hist.load(hist_dir)
    df = build_examples(lake, source, dates=[d], hist=hist, lag=C.LAG,
                        sample_runs_frac=V2_SETTINGS["sample_runs_frac"], seed=V2_SETTINGS["seed"],
                        age_max_min=V2_SETTINGS["age_max_min"], fresh_share=V2_SETTINGS["fresh_share"],
                        stats=stats)
    df = df.with_columns(pl.lit("prospective").alias("split"))
    write_examples(df, lake, version)
    return df


def score_frame(ex: pl.DataFrame, preds: dict, roles: dict, *, scored_at: datetime) -> pl.DataFrame:
    """Long table on common support (label-eligible rows every model forecasts)."""
    from tle.eval.metrics import common_support

    ex = ex.with_columns(C.horizon_bucket_expr())
    long, _ = common_support(ex, preds, by=("horizon_bucket", "freshness"))
    return long.with_columns(
        pl.col("model").replace_strict(roles, return_dtype=pl.Utf8).alias("role"),
        pl.lit(scored_at).cast(C.UTC_TS).alias("scored_at"),
        pl.col("_row").cast(pl.Int64),
    ).select("service_date", "_row", "run_id", "horizon_bucket", "freshness", "r",
             "q10", "q50", "q90", "model", "role", "scored_at")


def append_scores(new: pl.DataFrame, out_dir: Path = OUT_DIR) -> Path:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / SCORES
    if p.exists():
        old = pl.read_parquet(p)
        keys = new.select("service_date", "model").unique()
        old = old.join(keys, on=["service_date", "model"], how="anti")   # re-score replaces
        new = pl.concat([old, new.select(old.columns)], how="vertical")
    tmp = p.with_name(SCORES + ".tmp")
    new.sort("service_date", "model", "_row").write_parquet(tmp)
    tmp.replace(p)
    return p


# ------------------------------------------------------------------------------- summaries
def _metrics(lf: pl.DataFrame, by: list[str]) -> pl.DataFrame:
    ae = (pl.col("q50") - pl.col("r")).abs()
    return (lf.group_by([*by, "role", "model"]).agg(
        pl.len().alias("n"), pl.col("run_id").n_unique().alias("n_runs"),
        ae.mean().alias("mae"), ae.median().alias("median_ae"),
        (pl.col("q50") - pl.col("r")).mean().alias("bias"),
        ((pl.col("q10") <= pl.col("r")) & (pl.col("r") <= pl.col("q90"))).mean().alias("coverage"),
        (pl.col("q90") - pl.col("q10")).median().alias("width_median"),
    ).sort([*by, "role", "model"]))


def paired_vs(scores: pl.DataFrame, model: str, base: str = CF, *, by: list[str] = (),
              n_boot: int = 500, seed: int = 0) -> pl.DataFrame:
    """MAE(model) - MAE(base) on shared rows, day-cluster bootstrap CI (needs >= 2 days)."""
    by = list(by)
    k = ["service_date", "_row"]
    a = scores.filter(pl.col("model") == model).select(*k, *by, (pl.col("q50") - pl.col("r")).abs().alias("am"))
    b = scores.filter(pl.col("model") == base).select(*k, (pl.col("q50") - pl.col("r")).abs().alias("ab"))
    w = a.join(b, on=k, how="inner")
    gcols = by or ["group"]
    if not by:
        w = w.with_columns(pl.lit("all").alias("group"))
    daily = w.group_by([*gcols, "service_date"]).agg(pl.len().alias("n"), pl.col("am").sum(), pl.col("ab").sum())
    rng = np.random.default_rng(seed)
    rows = []
    for key, g in daily.sort([*gcols, "service_date"]).group_by(gcols, maintain_order=True):
        n, sm, sb = (g[c].to_numpy().astype(float) for c in ("n", "am", "ab"))
        N = n.sum()
        mb, mm = sb.sum() / N, sm.sum() / N
        lo = hi = float("nan")
        if len(n) >= 2:
            idx = rng.integers(0, len(n), size=(n_boot, len(n)))
            boot = (sm - sb)[idx].sum(axis=1) / n[idx].sum(axis=1)
            lo, hi = (float(x) for x in np.percentile(boot, [2.5, 97.5]))
        rows.append({**dict(zip(gcols, key)), "base": base, "model": model, "n": int(N),
                     "n_days": len(n), "mae_base": mb, "mae_model": mm, "delta": mm - mb,
                     "pct": 100 * (mm - mb) / mb if mb else float("nan"), "ci_lo": lo, "ci_hi": hi})
    return pl.DataFrame(rows) if rows else pl.DataFrame()


def summarize(scores: pl.DataFrame) -> dict[str, pl.DataFrame]:
    champs = scores.filter(pl.col("role") == "champion")["model"].unique().to_list()
    others = scores.filter(pl.col("role") == "challenger")["model"].unique().to_list()
    per_day = _metrics(scores, ["service_date"])
    cf = per_day.filter(pl.col("model") == CF).select("service_date", pl.col("mae").alias("_cf"))
    per_day = per_day.join(cf, on="service_date", how="left").with_columns(
        (100 * (pl.col("mae") / pl.col("_cf") - 1)).alias("vs_cf_pct")).drop("_cf")
    pooled = _metrics(scores, [])
    cfm = pooled.filter(pl.col("model") == CF)["mae"]
    if cfm.len():
        pooled = pooled.with_columns((100 * (pl.col("mae") / cfm[0] - 1)).alias("vs_cf_pct"))
    tables = {"Pooled over prospective days": pooled, "Per day": per_day,
              "By freshness (pooled)": _metrics(scores, ["freshness"]),
              "By horizon (pooled)": _metrics(scores, ["horizon_bucket"])}
    paired = [paired_vs(scores, m) for m in champs + others]
    paired += [paired_vs(scores, o, base=c) for c in champs for o in others]
    paired = [p for p in paired if p.height]
    if paired:
        tables["Paired MAE (day-bootstrap CI; needs >= 2 days)"] = pl.concat(paired, how="diagonal_relaxed")
    ph = [paired_vs(scores, m, by=["horizon_bucket"]) for m in champs]
    ph = [p for p in ph if p.height]
    if ph:
        tables["Champion vs carry-forward by horizon"] = pl.concat(ph, how="diagonal_relaxed")
    return tables


def write_reports(scores: pl.DataFrame, out_dir: Path, days: list[date], meta: dict) -> list[Path]:
    from tle.eval.report import render_report, to_json, write_report

    out_dir = Path(out_dir)
    written = []
    for d in days:
        sd = scores.filter(pl.col("service_date") == d)
        if not sd.height:
            continue
        t = summarize(sd)
        t.pop("Per day", None)
        m = {**meta, "title": f"Prospective evaluation — service date {d}", "service_date": str(d)}
        written.append(write_report(render_report(m, t), out_dir / f"{d}.md"))
    allt = summarize(scores)
    dd = sorted(scores["service_date"].unique().to_list())
    m = {**meta, "title": "Prospective evaluation — cumulative summary",
         "days_scored": f"{len(dd)} ({dd[0]} .. {dd[-1]})" if dd else "0"}
    written.append(write_report(render_report(m, allt), out_dir / "summary.md"))
    to_json(allt, out_dir / "summary.json", meta=m)
    return written


# ------------------------------------------------------------------------------- orchestration
def run(lake: str | Path = "data/lake", *, source: str = "pjay_live", champion_dir: Path | None = None,
        challenger_dir: Path | None = CHALLENGER, out_dir: Path = OUT_DIR, last_file: date | None = None,
        dates: list[date] | None = None, dry_run: bool = False, log=print) -> dict:
    """Score every eligible prospective day not yet scored. Returns a summary dict."""
    from tle.ops.promote import champion_dir as _champ
    from tle.ops.sync import last_file_date

    t0 = time.time()
    lake, out_dir = Path(lake), Path(out_dir)
    cdir = Path(champion_dir) if champion_dir else _champ()
    card = json.loads((cdir / "card.json").read_text(encoding="utf-8"))
    used = model_used_through(card)
    last_file = last_file or last_file_date(lake, source)
    champ_name = card.get("version") or cdir.name
    if dates is None:
        dates = select_dates(lake_service_dates(lake, source), used_through=used, last_file=last_file,
                             scored=scored_dates(out_dir, champ_name))
    info = {"champion": champ_name, "champion_dir": cdir.as_posix(), "model_used_through": str(used),
            "last_file_date": str(last_file) if last_file else None,
            "complete_through": str(complete_through(last_file)) if last_file else None,
            "dates": [str(d) for d in dates], "scored": [], "dry_run": dry_run}
    if log:
        log(f"[prospective] champion={champ_name} used_through={used} last_file={last_file} -> "
            f"dates to score: {[str(d) for d in dates] or 'none'}")
    if dry_run or not dates:
        info["seconds"] = round(time.time() - t0, 1)
        return info
    scorer = Scorer(cdir, challenger_dir, log=log)
    hist_dir = lake / "features" / f"v={card.get('features_version', '2')}" / "_hist"
    now = datetime.now(UTC)
    stats_all = {}
    for d in dates:
        td = time.time()
        st: dict = {}
        ex = build_day(lake, source, d, hist_dir, stats=st)
        if not ex.height or not ex["label_eligible"].any():
            if log:
                log(f"[prospective] {d}: no eligible examples, skipped")
            continue
        preds, roles = scorer.predict(ex, lake, source)
        long = score_frame(ex, preds, roles, scored_at=now)
        append_scores(long, out_dir)
        info["scored"].append(str(d))
        stats_all[str(d)] = {"rows": ex.height, "eligible": int(ex["label_eligible"].sum()),
                             "scored_rows": long.filter(pl.col("role") == "champion").height,
                             "models": list(preds), "seconds": round(time.time() - td, 1),
                             "runs_sampled": st.get("runs_sampled")}
        if log:
            log(f"[prospective] {d}: {ex.height:,} examples, {stats_all[str(d)]['scored_rows']:,} scored "
                f"rows, models={list(preds)} in {time.time() - td:.0f}s")
    info["build"] = stats_all
    scores = load_scores(out_dir)
    if scores is not None and scores.height:
        meta = {"generated_at": now.isoformat(timespec="seconds"), "champion": champ_name,
                "model_used_through": str(used), "features": f"v={FEATURES_VERSION} (v2 settings: "
                f"{json.dumps(V2_SETTINGS)}; frozen hist {hist_dir.as_posix()})",
                "evidence": "station-reported observations only; common support of all models",
                "data_source": "pjay-in/indian-railways-delays (NTES, CC BY 4.0), source=pjay_live"}
        info["reports"] = [p.as_posix() for p in write_reports(scores, out_dir,
                                                                [date.fromisoformat(s) for s in info["scored"]], meta)]
    info["seconds"] = round(time.time() - t0, 1)
    return info


def load_scores(out_dir: Path = OUT_DIR) -> pl.DataFrame | None:
    p = Path(out_dir) / SCORES
    return pl.read_parquet(p) if p.exists() else None
