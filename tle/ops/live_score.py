"""Honest live scoring (card C38): yesterday's LIVE forecasts vs next-morning NTES actuals.

Each morning the pjay-in daily feed brings official NTES actual times for runs that finished the
day before. `score_live_day` joins the forecast ledger rows issued in LIVE mode for one service
date (= run origin date, the ledger partition) to the label-eligible, station-reported NTES
arrivals in the lake and scores what riders were actually shown.

Ledger: <lake>/ledger/service_date=YYYY-MM-DD/part-*.parquet (tle.serve.ledger.SCHEMA).

Which ledger rows are LIVE (`live_rule` in every report):
  1. If a ledger row carries an explicit marker it wins: column `mode` ("live" = live) or, when
     `mode` is absent/null, column `source` (== tle.live.contract.SOURCE = live). The current
     ledger schema has neither column (the model name is the same in live and replay), so:
  2. Fallback: rows whose service_date has RailRadar observations in the lake
     (events/observation/service_date=D/source=railradar_live). Live data exists only for days
     the collector ran, and replays before Phase 8 only cover pjay days, so this cleanly excludes
     all historical replays. Caveat: a replay session run over such a date after the fact would
     also be counted — adding a `mode` column to the ledger (C36/integrator) removes that gap.

Actuals: events/actual/service_date=D/source=pjay_live, label_eligible AND arr_reported AND
act_arr not null, matched on (run_id, seq). Forecasts issued at or after the actual arrival are
not forecasts and are dropped (counted). Duplicate fc_id rows (server restarts) count once.

Metrics, on the SAME rows for model and carry-forward (common support: eta and carry_forward both
present; DARK/EXCEPTION rows have no ETA and are only counted): error = predicted - actual in
minutes (positive = predicted too late); MAE, median AE, bias, share within 5 min; coverage of
the 80% window [lo, hi] (rows with a window) and its median width. Grouped overall, by horizon
bucket (scheduled arrival - issued_at, the training horizon definition; "unknown" if no
schedule), by freshness tier (ledger `tier`), and by tier x horizon, each with counts.

Outputs (out_dir, default reports/live/): <date>.json + <date>.md per day, and summary.json
(cumulative, rebuilt from every <date>.json: per-day rows + n-weighted pooled metrics).
"""
from __future__ import annotations

import json
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import polars as pl

from tle.features.contract import horizon_bucket_expr
from tle.live.contract import SOURCE as LIVE_SOURCE

OUT_DIR = Path("reports/live")
ACTUAL_SOURCE = "pjay_live"
NOMINAL = 0.8
WITHIN_MIN = 5.0
_DATE_JSON = re.compile(r"^\d{4}-\d{2}-\d{2}\.json$")
RULE_MARKER = "ledger row marker (mode == 'live' or source == '%s')" % LIVE_SOURCE
RULE_DATE = ("service date has %s observations in the lake (ledger has no live/replay marker)"
             % LIVE_SOURCE)


# ------------------------------------------------------------------------------- lake readers
def _parts(d: Path) -> list[Path]:
    return sorted(p for p in d.glob("*.parquet") if p.is_file()) if d.exists() else []


def _read(files: list[Path]) -> pl.DataFrame | None:
    if not files:
        return None
    return pl.concat([pl.read_parquet(f) for f in files], how="diagonal_relaxed")


def live_observation_dates(lake: Path) -> set[date]:
    """Service dates with RailRadar (live) observations in the lake."""
    out = set()
    for d in (Path(lake) / "events" / "observation").glob("service_date=*"):
        if (d / f"source={LIVE_SOURCE}").exists():
            try:
                out.add(date.fromisoformat(d.name.split("=", 1)[1]))
            except ValueError:
                pass
    return out


def ledger_dates(lake: Path) -> list[date]:
    out = []
    for d in (Path(lake) / "ledger").glob("service_date=*"):
        try:
            sd = date.fromisoformat(d.name.split("=", 1)[1])
        except ValueError:
            continue
        if _parts(d):
            out.append(sd)
    return sorted(out)


def load_ledger(lake: Path, service_date: date) -> pl.DataFrame | None:
    return _read(_parts(Path(lake) / "ledger" / f"service_date={service_date.isoformat()}"))


def load_actuals(lake: Path, service_date: date, source: str = ACTUAL_SOURCE) -> pl.DataFrame | None:
    """Label-eligible, station-reported arrivals (run_id, seq, act_arr)."""
    df = _read(_parts(Path(lake) / "events" / "actual" / f"service_date={service_date.isoformat()}"
                      / f"source={source}"))
    if df is None:
        return None
    return (df.filter(pl.col("label_eligible").fill_null(False) & pl.col("arr_reported").fill_null(False)
                      & pl.col("act_arr").is_not_null())
              .select("run_id", pl.col("seq").cast(pl.Int16), "act_arr")
              .unique(["run_id", "seq"], keep="first"))


def load_schedule(lake: Path, service_date: date) -> pl.DataFrame | None:
    """Scheduled arrivals per (run_id, seq); official pjay schedule preferred over live."""
    base = Path(lake) / "events" / "schedule_rev" / f"service_date={service_date.isoformat()}"
    frames = []
    for rank, src in enumerate((ACTUAL_SOURCE, LIVE_SOURCE)):
        df = _read(_parts(base / f"source={src}"))
        if df is not None and "sched_arr" in df.columns:
            frames.append(df.select("run_id", pl.col("seq").cast(pl.Int16), "sched_arr",
                                    pl.lit(rank).alias("_rank")))
    if not frames:
        return None
    return (pl.concat(frames, how="vertical_relaxed").sort("_rank")
              .unique(["run_id", "seq"], keep="first", maintain_order=True).drop("_rank"))


def select_live(ledger: pl.DataFrame, service_date: date, live_dates: set[date]) -> tuple[pl.DataFrame, str]:
    """(live rows, rule used). See module docstring."""
    marker = None
    if "mode" in ledger.columns:
        marker = pl.col("mode").cast(pl.Utf8).str.to_lowercase() == "live"
        if "source" in ledger.columns:
            marker = pl.when(pl.col("mode").is_not_null()).then(marker).otherwise(
                pl.col("source") == LIVE_SOURCE)
    elif "source" in ledger.columns:
        marker = pl.col("source") == LIVE_SOURCE
    date_ok = service_date in live_dates
    if marker is None:
        return (ledger if date_ok else ledger.head(0)), RULE_DATE
    # Rows without any marker value fall back to the date rule.
    return ledger.filter(marker.fill_null(pl.lit(date_ok))), RULE_MARKER + "; else " + RULE_DATE


# ------------------------------------------------------------------------------- scoring
def _minutes(e: pl.Expr) -> pl.Expr:
    return e.dt.total_milliseconds().cast(pl.Float64) / 60_000.0


def scored_rows(live: pl.DataFrame, actuals: pl.DataFrame, sched: pl.DataFrame | None) -> tuple[pl.DataFrame, dict]:
    """Row-level frame on common support + counts."""
    counts = {"live_rows": live.height}
    live = live.unique("fc_id", keep="first", maintain_order=True)
    counts["live_unique"] = live.height
    j = live.with_columns(pl.col("seq").cast(pl.Int16)).join(actuals, on=["run_id", "seq"], how="inner")
    counts["matched_actual"] = j.height
    j = j.filter(pl.col("issued_at") < pl.col("act_arr"))
    counts["issued_after_arrival_dropped"] = counts["matched_actual"] - j.height
    counts["no_eta"] = j.filter(pl.col("eta").is_null()).height
    j = j.filter(pl.col("eta").is_not_null() & pl.col("carry_forward").is_not_null())
    counts["scored"] = j.height
    if sched is not None:
        j = j.join(sched, on=["run_id", "seq"], how="left")
    else:
        j = j.with_columns(pl.lit(None, dtype=pl.Datetime("ms", "UTC")).alias("sched_arr"))
    j = j.with_columns(
        _minutes(pl.col("eta") - pl.col("act_arr")).alias("err_model"),
        _minutes(pl.col("carry_forward") - pl.col("act_arr")).alias("err_cf"),
        _minutes(pl.col("sched_arr") - pl.col("issued_at")).alias("horizon_min"),
        (pl.col("lo").is_not_null() & pl.col("hi").is_not_null()).alias("has_window"),
    ).with_columns(
        pl.when(pl.col("horizon_min").is_null()).then(pl.lit("unknown"))
          .otherwise(horizon_bucket_expr()).alias("horizon_bucket"),
        pl.when(pl.col("has_window")).then(
            (pl.col("lo") <= pl.col("act_arr")) & (pl.col("act_arr") <= pl.col("hi"))).alias("inside"),
        pl.when(pl.col("has_window")).then(_minutes(pl.col("hi") - pl.col("lo"))).alias("width_min"),
    )
    return j, counts


def _aggs() -> list[pl.Expr]:
    am, ac = pl.col("err_model").abs(), pl.col("err_cf").abs()
    return [
        pl.len().alias("n"), pl.col("run_id").n_unique().alias("n_runs"),
        pl.struct("run_id", "seq").n_unique().alias("n_targets"),
        am.mean().alias("mae_model"), ac.mean().alias("mae_cf"),
        am.median().alias("median_ae_model"), ac.median().alias("median_ae_cf"),
        pl.col("err_model").mean().alias("bias_model"), pl.col("err_cf").mean().alias("bias_cf"),
        (am <= WITHIN_MIN).mean().alias("within5_model"), (ac <= WITHIN_MIN).mean().alias("within5_cf"),
        pl.col("has_window").sum().cast(pl.Int64).alias("n_window"),
        pl.col("inside").drop_nulls().cast(pl.Float64).mean().alias("coverage"),
        pl.col("width_min").drop_nulls().median().alias("width_median"),
    ]


def _finish(t: pl.DataFrame) -> pl.DataFrame:
    return t.with_columns(
        (pl.col("mae_model") - pl.col("mae_cf")).alias("delta"),
        pl.when(pl.col("mae_cf") > 0).then(100 * (pl.col("mae_model") / pl.col("mae_cf") - 1))
          .alias("vs_cf_pct"),
        pl.lit(NOMINAL).alias("nominal"))


def group_metrics(rows: pl.DataFrame, by: list[str]) -> pl.DataFrame:
    if not by:
        return _finish(rows.select(_aggs()).with_columns(pl.lit("all").alias("group")))
    order = {"0-15": 0, "15-30": 1, "30-60": 2, "60-90": 3, "90-180": 4, "180+": 5, "unknown": 6,
             "FRESH": 0, "AGING": 1, "STALE": 2}
    t = rows.group_by(by).agg(_aggs())
    t = t.with_columns([pl.col(c).replace_strict(order, default=9, return_dtype=pl.Int32).alias(f"_o{i}")
                        for i, c in enumerate(by)])
    return _finish(t.sort([f"_o{i}" for i in range(len(by))]).drop([f"_o{i}" for i in range(len(by))]))


def _clean(v):
    if isinstance(v, float) and v != v:
        return None
    return v


def _records(df: pl.DataFrame) -> list[dict]:
    return [{k: _clean(v) for k, v in r.items()} for r in df.to_dicts()]


# ------------------------------------------------------------------------------- main entry
def score_live_day(lake: Path, service_date: date, *, out_dir: Path = OUT_DIR, write: bool = True,
                   live_dates: set[date] | None = None) -> dict:
    """Score one service date's LIVE forecasts against NTES actuals; write <date>.json/.md and
    refresh summary.json. Never raises for missing data: returns status
    "scored" | "no_live_forecasts" | "no_actuals" | "no_scorable_rows"."""
    lake, out_dir = Path(lake), Path(out_dir)
    live_dates = live_observation_dates(lake) if live_dates is None else live_dates
    res: dict = {"service_date": service_date.isoformat(),
                 "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
                 "actuals_source": ACTUAL_SOURCE, "live_source": LIVE_SOURCE,
                 "live_rule": RULE_DATE, "models": [], "counts": {}, "overall": None,
                 "by_horizon": [], "by_tier": [], "by_tier_horizon": []}
    ledger = load_ledger(lake, service_date)
    res["counts"]["ledger_rows"] = 0 if ledger is None else ledger.height
    live = None
    if ledger is not None:
        live, res["live_rule"] = select_live(ledger, service_date, live_dates)
    if live is None or not live.height:
        res.update(status="no_live_forecasts",
                   message=f"no live forecasts in the ledger for service date {service_date}")
        return _emit(res, out_dir, write)
    res["models"] = sorted(m for m in live["model"].unique().to_list() if m)
    actuals = load_actuals(lake, service_date)
    if actuals is None or not actuals.height:
        res["counts"]["live_rows"] = live.height
        res.update(status="no_actuals",
                   message=f"{live.height} live forecasts but no label-eligible NTES actuals yet "
                           f"for {service_date}")
        return _emit(res, out_dir, write)
    rows, counts = scored_rows(live, actuals, load_schedule(lake, service_date))
    res["counts"].update(counts)
    if not rows.height:
        res.update(status="no_scorable_rows",
                   message="live forecasts matched no reported arrival issued before the train arrived")
        return _emit(res, out_dir, write)
    res.update(status="scored", message=f"{rows.height} live forecasts scored against NTES actuals")
    res["overall"] = _records(group_metrics(rows, []))[0]
    res["by_horizon"] = _records(group_metrics(rows, ["horizon_bucket"]))
    res["by_tier"] = _records(group_metrics(rows, ["tier"]))
    res["by_tier_horizon"] = _records(group_metrics(rows, ["tier", "horizon_bucket"]))
    return _emit(res, out_dir, write)


def _emit(res: dict, out_dir: Path, write: bool) -> dict:
    if not write:
        return res
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / f"{res['service_date']}.json"
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
    tmp.replace(p)
    (out_dir / f"{res['service_date']}.md").write_text(render_day_md(res), encoding="utf-8")
    res["summary"] = write_summary(out_dir)["days_scored"]
    return res


# ------------------------------------------------------------------------------- markdown
_MD_COLS = ["n", "n_runs", "mae_model", "mae_cf", "vs_cf_pct", "bias_model", "within5_model",
            "within5_cf", "n_window", "coverage", "width_median"]
_SHARE = {"within5_model", "within5_cf", "coverage"}


def _cell(k: str, v) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        if k in _SHARE:
            return f"{100 * v:.1f}%"
        if k == "vs_cf_pct":
            return f"{v:+.1f}%"
        return f"{v:.1f}"
    return str(v)


def _md_table(rows: list[dict], keys: list[str]) -> list[str]:
    cols = keys + _MD_COLS
    out = ["| " + " | ".join(cols) + " |", "|" + "|".join("---" if c in keys else "---:" for c in cols) + "|"]
    out += ["| " + " | ".join(_cell(c, r.get(c)) for c in cols) + " |" for r in rows]
    return out


def render_day_md(res: dict) -> str:
    out = [f"# Live scoring — service date {res['service_date']}", "",
           f"- **Status**: {res['status']} — {res.get('message', '')}",
           f"- **Live rows identified by**: {res['live_rule']}",
           f"- **Actuals**: NTES via pjay-in ({res['actuals_source']}), label-eligible station-reported arrivals",
           f"- **Models**: {', '.join(res['models']) or '—'}",
           f"- **Counts**: " + "; ".join(f"{k} {v}" for k, v in res["counts"].items()),
           f"- **Generated**: {res['generated_at']}", "",
           "Error = predicted − actual arrival (minutes). Model and carry-forward are scored on the "
           "same rows; coverage is the share of actual arrivals inside the 80% window.", ""]
    if res["status"] != "scored":
        return "\n".join(out)
    out += ["## Overall", ""] + _md_table([res["overall"]], ["group"]) + [""]
    out += ["## By horizon", ""] + _md_table(res["by_horizon"], ["horizon_bucket"]) + [""]
    out += ["## By freshness tier", ""] + _md_table(res["by_tier"], ["tier"]) + [""]
    out += ["## By tier and horizon", ""] + _md_table(res["by_tier_horizon"], ["tier", "horizon_bucket"]) + [""]
    return "\n".join(out)


# ------------------------------------------------------------------------------- summary
_MEAN_N = ["mae_model", "mae_cf", "median_ae_model", "median_ae_cf", "bias_model", "bias_cf",
           "within5_model", "within5_cf"]


def _pool(groups: list[dict]) -> dict | None:
    """n-weighted pool of per-day group metrics (coverage weighted by n_window; medians become
    n-weighted means of daily medians and are labelled as such)."""
    groups = [g for g in groups if g and g.get("n")]
    if not groups:
        return None
    n = sum(g["n"] for g in groups)
    out = {"n": n, "n_days": len(groups), "n_runs_sum": sum(g.get("n_runs") or 0 for g in groups)}
    for k in _MEAN_N:
        vals = [(g[k], g["n"]) for g in groups if g.get(k) is not None]
        w = sum(x for _, x in vals)
        out[k] = sum(v * x for v, x in vals) / w if w else None
    nw = sum(g.get("n_window") or 0 for g in groups)
    out["n_window"] = nw
    cv = [(g["coverage"], g["n_window"]) for g in groups if g.get("coverage") is not None and g.get("n_window")]
    out["coverage"] = sum(v * x for v, x in cv) / sum(x for _, x in cv) if cv else None
    wv = [(g["width_median"], g["n_window"]) for g in groups if g.get("width_median") is not None and g.get("n_window")]
    out["width_median_mean_of_days"] = sum(v * x for v, x in wv) / sum(x for _, x in wv) if wv else None
    out["delta"] = (out["mae_model"] - out["mae_cf"]) if out["mae_model"] is not None and out["mae_cf"] is not None else None
    out["vs_cf_pct"] = 100 * (out["mae_model"] / out["mae_cf"] - 1) if out.get("mae_cf") else None
    out["nominal"] = NOMINAL
    return out


def _pool_by(days: list[dict], key: str, gcols: list[str]) -> list[dict]:
    buckets: dict[tuple, list[dict]] = {}
    for d in days:
        for g in d.get(key) or []:
            buckets.setdefault(tuple(g.get(c) for c in gcols), []).append(g)
    out = []
    for k, gs in buckets.items():
        p = _pool(gs)
        if p:
            out.append({**dict(zip(gcols, k)), **p})
    return out


def write_summary(out_dir: Path = OUT_DIR) -> dict:
    """Rebuild summary.json from every <date>.json in out_dir."""
    out_dir = Path(out_dir)
    days = []
    for p in sorted(out_dir.glob("*.json")):
        if _DATE_JSON.match(p.name):
            try:
                days.append(json.loads(p.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
    scored = [d for d in days if d.get("status") == "scored"]
    per_day = []
    for d in days:
        o = d.get("overall") or {}
        per_day.append({"service_date": d["service_date"], "status": d.get("status"),
                        "models": d.get("models", []), "n": o.get("n", 0), "n_runs": o.get("n_runs"),
                        **{k: o.get(k) for k in ("mae_model", "mae_cf", "vs_cf_pct", "bias_model",
                                                 "within5_model", "coverage", "n_window")}})
    summary = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "title": "Live forecasts scored against next-day NTES actuals",
        "actuals_source": ACTUAL_SOURCE, "live_source": LIVE_SOURCE,
        "live_rule": scored[-1]["live_rule"] if scored else (days[-1]["live_rule"] if days else RULE_DATE),
        "days_reported": len(days), "days_scored": len(scored),
        "first_day": scored[0]["service_date"] if scored else None,
        "last_day": scored[-1]["service_date"] if scored else None,
        "pooled": _pool([d.get("overall") for d in scored]),
        "pooled_by_tier": _pool_by(scored, "by_tier", ["tier"]),
        "pooled_by_horizon": _pool_by(scored, "by_horizon", ["horizon_bucket"]),
        "days": per_day,
        "note": None if scored else "no live forecasts scored yet",
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / "summary.json"
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(summary, indent=1, default=str), encoding="utf-8")
    tmp.replace(p)
    return summary


# ------------------------------------------------------------------------------- daily driver
def dates_to_score(lake: Path, out_dir: Path = OUT_DIR, *, complete_through: date | None = None) -> list[date]:
    """Ledger dates that are live (per the date rule or a marker), complete, and not yet
    successfully scored. Dates previously reported as no_actuals etc. are retried."""
    lake, out_dir = Path(lake), Path(out_dir)
    live = live_observation_dates(lake)
    out = []
    for d in ledger_dates(lake):
        if complete_through is not None and d > complete_through:
            continue
        prev = out_dir / f"{d.isoformat()}.json"
        if prev.exists():
            try:
                if json.loads(prev.read_text(encoding="utf-8")).get("status") == "scored":
                    continue
            except (OSError, ValueError):
                pass
        if d in live:
            out.append(d)
            continue
        led = load_ledger(lake, d)   # explicit markers may make a non-RailRadar date live
        if led is not None and ("mode" in led.columns or "source" in led.columns):
            if select_live(led, d, live)[0].height:
                out.append(d)
    return out


def run(lake: str | Path = "data/lake", *, out_dir: Path = OUT_DIR, last_file: date | None = None,
        dry_run: bool = False, log=print) -> dict:
    """Score every pending live day. `last_file` = newest pjay file date (complete = last - 2,
    as tle.ops.prospective)."""
    lake = Path(lake)
    ct = (last_file - timedelta(days=2)) if last_file else None
    dates = dates_to_score(lake, out_dir, complete_through=ct)
    info = {"complete_through": ct.isoformat() if ct else None,
            "dates": [d.isoformat() for d in dates], "results": {}, "dry_run": dry_run}
    if log:
        log(f"[live_score] complete_through={ct} dates: {info['dates'] or 'none'}")
    if dry_run:
        return info
    live = live_observation_dates(lake)
    for d in dates:
        r = score_live_day(lake, d, out_dir=out_dir, live_dates=live)
        info["results"][d.isoformat()] = {"status": r["status"], "n": (r.get("overall") or {}).get("n", 0)}
        if log:
            log(f"[live_score] {d}: {r['status']} — {r.get('message')}")
    return info
