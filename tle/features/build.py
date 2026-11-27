"""Point-in-time forecast-example builder (card C6, design §09).

Output: exactly `contract.EXAMPLE_SCHEMA` (one row = one forecast issued at `issue_at` for
the arrival of one run at one later stop).

Rules (v1):
  * Runs with ANY `exception` row (cancelled, incomplete, partially_cancelled, diverted,
    not_started, ...) are excluded entirely, both here and in the hist fit.
  * Evidence = observations with reported == True and event in (ARR, DEP) only.
  * Effective availability of an observation = occurred_at + lag (contract.LAG). The
    lake's `available_at` for pjay_live is a batch publish time ("published"), which is
    not a real-time availability, so the contract's assumed-lag rule is used instead.
  * Issue events = every evidence event not at the run's last scheduled stop.
    issue_at = occurred_at + lag. Events are ordered per run by (occurred_at, seq,
    ARR-before-DEP); d_prev / n_reported_so_far follow that order, so every feature only
    uses observations with occurred_at + lag <= issue_at.
  * dwell_over_min (DEP issue events only) uses the reported ARR observation at the same
    stop with occurred_at <= the DEP occurred_at (hence also PIT-valid).
  * Targets = stops with seq > issue_seq, sched_arr not null,
    stops_ahead <= MAX_STOPS_AHEAD and sched_gap_min <= MAX_HORIZON_MIN. The scheduled
    time of the issue event is sched_arr for ARR and sched_dep for DEP (falling back to
    the other when null); rows where it is unknown are dropped.
  * Labels: y_arr_delay = arr_delay_min at target, else (act_arr - sched_arr) minutes;
    r = y - d_last; label_eligible from `actual` (null -> False). Rows whose target
    act_arr + lag <= issue_at (target already reached when the forecast is issued) are
    dropped and counted as `leak_dropped`.

Options added by C29 (default off = v1/v2 behaviour, checked by jobs/features_repro_check.py):
  * disrupted=True: runs whose exception kinds are all in contract.DISRUPTED_KEEP_KINDS
    (incomplete, partially_cancelled, diverted) are kept. The cut / diversion point is not in
    the pjay feeds (exception from_seq is always null), so it is taken from the data: the
    last scheduled seq with a usable evidence observation (if the exception has a from_seq,
    the cut is min(that, from_seq)). Only targets with seq <= cut are used; evidence after
    the cut cannot exist by construction. Within that, only targets with an eligible label
    are trained/scored (the label rule already requires a station-reported actual).
    cancelled / not_started / unknown kinds still exclude the whole run. The hist priors are
    unchanged (completed runs only).
  * archive_evidence=True: observations with reported == null from archive sources
    (tle.ingest.labels.ARCHIVE_SOURCES: pjay_2025, iitkgp) count as evidence. reported ==
    False (NTES-filled live estimates) never counts. pjay_2025 has one delay per stop (origin
    DEP, then ARR only), a single timetable and completed runs only, so its examples have no
    dwell_over_min and issue events are mostly arrivals.
"""
from __future__ import annotations

import shutil
import time
import zlib
from datetime import date, timedelta
from pathlib import Path

import polars as pl

from tle.features import contract as C
from tle.features.hist import Hist, fit_hist
from tle.ingest.labels import ARCHIVE_SOURCES
from tle.lake import scan

IST = timedelta(hours=5, minutes=30)
_EV_RANK = {"ARR": 0, "DEP": 1}


# --------------------------------------------------------------------------- dates / split
def daily_runs(lake: Path, source: str) -> pl.DataFrame:
    return (
        scan(lake, "schedule_rev", sources=[source])
        .group_by("service_date").agg(pl.col("run_id").n_unique().alias("runs"))
        .sort("service_date").collect()
    )


def trim_dates(lake: Path, source: str) -> tuple[date, date]:
    """(date_min, date_max) after dropping LEADING service dates whose run count is
    < 50% of the median daily run count (feed start: only long runs are present)."""
    d = daily_runs(lake, source)
    if d.height == 0:
        raise ValueError(f"no schedule_rev rows for source {source!r}")
    thr = 0.5 * float(d["runs"].median())
    ok = (d["runs"] >= thr).to_list()
    first = ok.index(True) if True in ok else 0
    dates = d["service_date"].to_list()
    return dates[first], dates[-1]


def assign_split(df: pl.DataFrame, split: dict[str, tuple[date, date]] | None = None) -> pl.DataFrame:
    """Fill `split` from service_date: train/calib/test ranges (inclusive), else 'gap'."""
    if split is None:
        lo, hi = df["service_date"].min(), df["service_date"].max()
        split = C.default_split(lo, hi)
    e = pl.lit("gap")
    for name in reversed(list(split)):
        lo, hi = split[name]
        e = pl.when(pl.col("service_date").is_between(lo, hi)).then(pl.lit(name)).otherwise(e)
    return df.with_columns(e.cast(pl.Utf8).alias("split"))


# --------------------------------------------------------------------------- sampling
def _keep_frac(run_id: str, frac: float, seed: int) -> bool:
    return zlib.crc32(f"{seed}:{run_id}".encode()) / 2**32 < frac


def sample_run_ids(run_ids, frac: float, seed: int = 0) -> list[str]:
    """Deterministic (version-independent) run sampling by crc32 of seed:run_id."""
    if frac >= 1.0:
        return list(run_ids)
    return [r for r in run_ids if _keep_frac(r, frac, seed)]


def _minutes(e: pl.Expr) -> pl.Expr:
    return e.dt.total_milliseconds().cast(pl.Float64) / 60000.0


# --------------------------------------------------------------------------- shared per-issue-event code
# Used by build_examples (training) AND tle.serve (serving), so both compute features with the
# same code. Inputs are plain frames; nothing here reads the lake.
def run_info(sched: pl.DataFrame) -> pl.DataFrame:
    """Per run: stops_total, last_seq, train_no, category, service_date (from schedule rows)."""
    return sched.group_by("run_id").agg(
        pl.len().cast(pl.Int16).alias("stops_total"),
        pl.col("seq").max().alias("last_seq"),
        pl.col("train_no").first(),
        pl.col("category").first(),
        pl.col("service_date").first(),
    )


def evidence_sequence(obs: pl.DataFrame, sched: pl.DataFrame) -> pl.DataFrame:
    """Reported evidence events in per-run order with their point-in-time evidence features.

    obs:   run_id, seq, event, occurred_at, delay_min  (reported ARR/DEP, occurred_at not null)
    sched: run_id, seq, station, sched_arr, sched_dep
    Order per run: (occurred_at, seq, ARR-before-DEP). Every feature of a row uses only that row
    and the rows before it (plus, for dwell_over_min, a reported ARR at the same stop that
    happened no later than the DEP), so any prefix of a run's sequence is exactly what was
    known at that point. Adds: station, sched_arr, sched_dep, _rk, d_last, d_prev, d_trend,
    n_reported_so_far, sched_issue, dwell_over_min. Sorted by (run_id, occurred_at, seq, _rk).
    """
    ev = (
        obs.join(sched.select("run_id", "seq", "station", "sched_arr", "sched_dep"),
                 on=["run_id", "seq"], how="inner")
        .with_columns(pl.col("event").replace_strict(_EV_RANK, return_dtype=pl.Int8).alias("_rk"))
        .sort("run_id", "occurred_at", "seq", "_rk")
        .with_columns(
            pl.col("delay_min").cast(pl.Float32).alias("d_last"),
            pl.col("delay_min").shift(1).over("run_id").cast(pl.Float32).alias("d_prev"),
            (pl.int_range(pl.len()).over("run_id") + 1).cast(pl.Int16).alias("n_reported_so_far"),
            pl.when(pl.col("event") == "ARR")
            .then(pl.coalesce("sched_arr", "sched_dep"))
            .otherwise(pl.coalesce("sched_dep", "sched_arr")).alias("sched_issue"),
        )
    )
    # dwell at DEP: reported ARR at the same stop that happened no later than the DEP
    arr_at = obs.filter(pl.col("event") == "ARR").group_by("run_id", "seq").agg(
        pl.col("occurred_at").min().alias("_arr_occ")
    )
    return (
        ev.join(arr_at, on=["run_id", "seq"], how="left")
        .with_columns(
            pl.when(
                (pl.col("event") == "DEP") & (pl.col("_arr_occ") <= pl.col("occurred_at"))
                & pl.col("sched_arr").is_not_null() & pl.col("sched_dep").is_not_null()
            )
            .then(_minutes(pl.col("occurred_at") - pl.col("_arr_occ"))
                  - _minutes(pl.col("sched_dep") - pl.col("sched_arr")))
            .cast(pl.Float32).alias("dwell_over_min"),
            (pl.col("d_last") - pl.col("d_prev")).alias("d_trend"),
        )
        .drop("_arr_occ")
        .sort("run_id", "occurred_at", "seq", "_rk", maintain_order=True)
    )


def issue_frame(ev: pl.DataFrame) -> pl.DataFrame:
    """Issue rows from evidence rows that also carry issue_at, evidence_age_min and run_info."""
    return ev.select(
        "run_id", "service_date", "train_no", "category", "stops_total",
        pl.col("seq").alias("issue_seq"), pl.col("station").alias("issue_station"),
        pl.col("event").alias("issue_event"), "issue_at", "sched_issue",
        "d_last", "d_prev", "d_trend", "dwell_over_min", "n_reported_so_far",
        "evidence_age_min", pl.col("occurred_at").alias("_evidence_at"),
    )


def target_frame(sched: pl.DataFrame) -> pl.DataFrame:
    """Candidate target stops (scheduled arrival known)."""
    return sched.filter(pl.col("sched_arr").is_not_null()).select(
        "run_id", pl.col("seq").alias("target_seq"), pl.col("station").alias("target_station"),
        pl.col("sched_arr").alias("sched_target_arr"),
    )


def issue_targets(issue: pl.DataFrame, targets: pl.DataFrame) -> pl.DataFrame:
    """Issue rows x later target stops within the model range (MAX_STOPS_AHEAD, MAX_HORIZON_MIN)."""
    max_gap = timedelta(minutes=C.MAX_HORIZON_MIN)
    return (
        issue.lazy()
        .join(targets.lazy(), on="run_id", how="inner")
        .filter(
            (pl.col("target_seq") > pl.col("issue_seq"))
            & ((pl.col("target_seq") - pl.col("issue_seq")) <= C.MAX_STOPS_AHEAD)
            & ((pl.col("sched_target_arr") - pl.col("sched_issue")) <= max_gap)
        )
        .collect()
    )


def forecast_features(ex: pl.DataFrame) -> pl.DataFrame:
    """Derived per-(issue, target) features: stops_ahead, sched_gap_min, horizon_min, progress,
    hour_ist, weekday, target_day_offset, plus the freshness stratum. hist_* are joined by
    Hist.join; labels are added by the caller (training only)."""
    ist_issue = pl.col("issue_at").dt.replace_time_zone(None) + IST
    ist_target = pl.col("sched_target_arr").dt.replace_time_zone(None) + IST
    return ex.with_columns(
        (pl.col("target_seq") - pl.col("issue_seq")).cast(pl.Int16).alias("stops_ahead"),
        _minutes(pl.col("sched_target_arr") - pl.col("sched_issue")).cast(pl.Float32).alias("sched_gap_min"),
        (_minutes(pl.col("sched_target_arr") - pl.col("issue_at")) + pl.col("d_last"))
        .cast(pl.Float32).alias("horizon_min"),
        (pl.col("issue_seq").cast(pl.Float32) / pl.col("stops_total").cast(pl.Float32)).alias("progress"),
        ist_issue.dt.hour().cast(pl.Int8).alias("hour_ist"),
        (pl.col("service_date").dt.weekday() - 1).cast(pl.Int8).alias("weekday"),
        (ist_target.dt.date() - pl.col("service_date")).dt.total_days().cast(pl.Int8).alias("target_day_offset"),
        C.freshness_expr(),
    )


# --------------------------------------------------------------------------- builder


def build_examples(
    lake: Path,
    source: str,
    *,
    dates,
    hist: Hist | None,
    lag: timedelta = C.LAG,
    sample_runs_frac: float = 1.0,
    seed: int = 0,
    stats: dict | None = None,
    age_max_min: float | None = None,
    fresh_share: float = C.FRESH_SHARE,
    context: bool = False,
    disrupted: bool = False,
    archive_evidence: bool = False,
) -> pl.DataFrame:
    """Build forecast examples for service `dates` ((lo, hi) tuple or list).

    Evidence age: with `age_max_min=None` every forecast is issued `lag` after its evidence
    (v1 behaviour, also used by the stress test). With `age_max_min` set (v2 training), each
    issue event gets age = lag with probability `fresh_share`, else uniform [0, age_max_min],
    deterministically from (seed, run_id, seq, event). Nothing newer than the issuing event
    is used, which simulates a feed that went quiet for that long.

    Returns a frame conforming to contract.EXAMPLE_SCHEMA with split='unassigned'.
    If `stats` is a dict, counters are accumulated into it.
    """
    st = stats if stats is not None else {}
    src = [source]
    lake = Path(lake)

    sched = (
        scan(lake, "schedule_rev", dates=dates, sources=src)
        .select("run_id", "train_no", "service_date", "seq", "station", "sched_arr", "sched_dep", "category")
        .collect()
    )
    exc = scan(lake, "exception", dates=dates, sources=src).collect()
    bad, kept_disrupted = _exception_runs(exc, disrupted)
    n_runs_all = sched["run_id"].n_unique()
    sched = sched.join(bad, on="run_id", how="anti")
    n_runs_ok = sched["run_id"].n_unique()
    keep = pl.DataFrame(
        {"run_id": sample_run_ids(sched["run_id"].unique().sort().to_list(), sample_runs_frac, seed)},
        schema={"run_id": pl.Utf8},
    )
    sched = sched.join(keep, on="run_id", how="semi")
    _add(st, "runs_total", n_runs_all)
    _add(st, "runs_exception_excluded", n_runs_all - n_runs_ok)
    _add(st, "runs_sampled", keep.height)
    if disrupted:
        _add(st, "runs_disrupted_kept", kept_disrupted.join(keep, on="run_id", how="semi").height)

    runinfo = run_info(sched)

    # ---- evidence: reported ARR/DEP observations
    obs = (
        scan(lake, "observation", dates=dates, sources=src)
        .filter(evidence_expr(archive_evidence) & pl.col("event").is_in(["ARR", "DEP"]))
        .select("run_id", "seq", "event", "occurred_at", "delay_min")
        .collect()
        .join(keep, on="run_id", how="semi")
        .filter(pl.col("occurred_at").is_not_null())
    )
    ev = evidence_sequence(obs, sched).with_columns(
        _age_expr(lag, age_max_min, fresh_share, seed).alias("evidence_age_min"))
    ev = ev.with_columns(
        (pl.col("occurred_at")
         + pl.duration(milliseconds=(pl.col("evidence_age_min") * 60_000).round().cast(pl.Int64)))
        .alias("issue_at"),
    )
    ev = ev.join(runinfo, on="run_id", how="inner").filter(pl.col("seq") < pl.col("last_seq"))
    _add(st, "issue_events", ev.height)
    n_null_sched = ev["sched_issue"].null_count() + ev["d_last"].null_count()
    ev = ev.filter(pl.col("sched_issue").is_not_null() & pl.col("d_last").is_not_null())
    _add(st, "issue_events_dropped_no_sched_or_delay", n_null_sched)

    ex = issue_targets(issue_frame(ev), target_frame(sched))
    if disrupted and kept_disrupted.height:
        cut = _cut_points(kept_disrupted, obs)
        n0 = ex.height
        ex = (ex.join(cut, on="run_id", how="left")
              .filter(pl.col("_cut_seq").is_null() | (pl.col("target_seq") <= pl.col("_cut_seq")))
              .drop("_cut_seq"))
        _add(st, "targets_dropped_after_cut", n0 - ex.height)
    act = (
        scan(lake, "actual", dates=dates, sources=src)
        .select("run_id", pl.col("seq").alias("target_seq"), "act_arr", "arr_delay_min", "label_eligible")
        .collect()
        .join(keep, on="run_id", how="semi")
    )
    ex = ex.join(act, on=["run_id", "target_seq"], how="left")
    # Data errors only: a later stop "arrived" no later than the evidence event itself.
    # (Targets reached during a stale-evidence gap are kept: at issue time nobody knew.)
    leak = pl.col("act_arr") <= pl.col("_evidence_at")
    n_leak = ex.select(leak.fill_null(False).sum()).item()
    ex = ex.filter(~leak.fill_null(False))
    _add(st, "leak_dropped", n_leak)

    ex = forecast_features(ex).with_columns(
        pl.coalesce(
            pl.col("arr_delay_min").cast(pl.Float64),
            _minutes(pl.col("act_arr") - pl.col("sched_target_arr")),
        ).cast(pl.Float32).alias("y_arr_delay"),
        pl.col("label_eligible").fill_null(False),
        pl.lit("unassigned").alias("split"),
    ).with_columns((pl.col("y_arr_delay") - pl.col("d_last")).cast(pl.Float32).alias("r"))

    if context:  # v3: other trains' point-in-time corridor context (C12)
        from tle.features.context import add_context

        ex = add_context(ex, lake, source, dates=dates, lag=lag, stats=st)
    if hist is not None:
        ex = hist.join(ex)
    else:
        ex = ex.with_columns(
            pl.lit(None, dtype=t).alias(c) for c, t in C.NUM_FEATURES.items() if c.startswith("hist_")
        )
    out = C.conform_examples(ex).sort("service_date", "run_id", "issue_at", "issue_seq", "issue_event", "target_seq")
    _add(st, "rows", out.height)
    return out


def evidence_expr(archive_evidence: bool = False) -> pl.Expr:
    """Which observations count as evidence. Default: reported == True only. With
    archive_evidence, also reported == null from ARCHIVE_SOURCES (never reported == False)."""
    rep_ = pl.col("reported").fill_null(False)
    if not archive_evidence:
        return rep_
    return rep_ | (pl.col("reported").is_null() & pl.col("source").is_in(list(ARCHIVE_SOURCES)))


def _exception_runs(exc: pl.DataFrame, disrupted: bool) -> tuple[pl.DataFrame, pl.DataFrame]:
    """(runs to exclude, kept disrupted runs with their min from_seq as `_from_seq`)."""
    if not disrupted:
        return (exc.select("run_id").unique(),
                pl.DataFrame(schema={"run_id": pl.Utf8, "_from_seq": pl.Int16}))
    g = exc.group_by("run_id").agg(
        pl.col("kind").is_in(list(C.DISRUPTED_KEEP_KINDS)).all().alias("_ok"),
        pl.col("from_seq").min().alias("_from_seq"),
    )
    return g.filter(~pl.col("_ok")).select("run_id"), g.filter(pl.col("_ok")).select("run_id", "_from_seq")


def _cut_points(kept: pl.DataFrame, obs: pl.DataFrame) -> pl.DataFrame:
    """Per kept disrupted run: last usable target seq = min(last evidence seq, from_seq).
    A run without evidence gets cut 0 (no targets)."""
    last = obs.group_by("run_id").agg(pl.col("seq").max().alias("_last_ev"))
    return (kept.join(last, on="run_id", how="left")
            .with_columns(pl.min_horizontal(pl.col("_last_ev").fill_null(0), pl.col("_from_seq"))
                          .cast(pl.Int16).alias("_cut_seq"))
            .select("run_id", "_cut_seq"))


def fit_hist_multi(lake: Path, train_dates_by_source: dict) -> Hist:
    """Hist priors on the union of several sources' TRAIN dates, same rules as
    tle.features.hist.fit_hist (label-eligible actuals of runs without exceptions)."""
    rows = []
    for source, dates in train_dates_by_source.items():
        src = [source]
        bad = scan(lake, "exception", dates=dates, sources=src).select("run_id").unique()
        runs = scan(lake, "schedule_rev", dates=dates, sources=src).select("run_id", "seq", "train_no", "sched_arr")
        rows.append(
            scan(lake, "actual", dates=dates, sources=src)
            .filter(pl.col("label_eligible"))
            .select("run_id", "seq", "station", "act_arr", "arr_delay_min", "dep_delay_min")
            .join(bad, on="run_id", how="anti")
            .join(runs, on=["run_id", "seq"], how="inner")
            .with_columns(pl.coalesce(
                pl.col("arr_delay_min").cast(pl.Float64),
                (pl.col("act_arr") - pl.col("sched_arr")).dt.total_seconds() / 60.0).alias("arr_d"))
            .with_columns(pl.coalesce("arr_d", pl.col("dep_delay_min").cast(pl.Float64)).alias("any_d"))
            .select("train_no", "station", pl.col("arr_d").cast(pl.Float32), pl.col("any_d").cast(pl.Float32))
            .collect()
        )
    act = pl.concat(rows)
    arr = act.filter(pl.col("arr_d").is_not_null())
    ts_arr = arr.group_by("train_no", "station").agg(
        pl.col("arr_d").median().cast(pl.Float32).alias("hist_target_delay_med"),
        pl.len().cast(pl.Int32).alias("hist_n"))
    ts_any = (act.filter(pl.col("any_d").is_not_null()).group_by("train_no", "station")
              .agg(pl.col("any_d").median().cast(pl.Float32).alias("hist_issue_delay_med")))
    st_arr = arr.group_by("station").agg(
        pl.col("arr_d").median().cast(pl.Float32).alias("hist_station_delay_med"))
    return Hist(ts_arr=ts_arr, ts_any=ts_any, st_arr=st_arr, train_dates=None)


def _age_expr(lag: timedelta, age_max_min: float | None, fresh_share: float, seed: int) -> pl.Expr:
    """Evidence age in minutes per issue event (see build_examples)."""
    lag_min = lag.total_seconds() / 60
    if age_max_min is None:
        return pl.lit(lag_min, dtype=pl.Float32)
    key = pl.concat_str([pl.lit(str(seed)), pl.col("run_id"), pl.col("seq").cast(pl.Utf8),
                         pl.col("event")], separator="|")
    # Two uniforms from one hash. Sampling only, so Polars-version stability isn't needed.
    h = key.hash(seed=seed)
    u1 = (h % 1_000_003).cast(pl.Float64) / 1_000_003
    u2 = ((h // 1_000_003) % 1_000_033).cast(pl.Float64) / 1_000_033
    return (pl.when(u1 < fresh_share).then(pl.lit(lag_min)).otherwise(u2 * age_max_min)
            .cast(pl.Float32))


def _add(st: dict, k: str, v: int) -> None:
    st[k] = st.get(k, 0) + int(v)


# --------------------------------------------------------------------------- IO
def features_dir(root: Path, version: str = "1") -> Path:
    return Path(root) / "features" / f"v={version}"


def write_examples(df: pl.DataFrame, root: Path, version: str = "1") -> dict[date, int]:
    """root/features/v={version}/service_date=YYYY-MM-DD/part-0.parquet (replaced per date)."""
    base = features_dir(root, version)
    out: dict[date, int] = {}
    if df.height == 0:
        return out
    for (sd,), part in df.partition_by("service_date", as_dict=True, maintain_order=True).items():
        p = base / f"service_date={sd.isoformat()}" / "part-0.parquet"
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        part.write_parquet(tmp)
        tmp.replace(p)
        out[sd] = part.height
    return out


def load_examples(root: Path, version: str = "1", splits: list[str] | None = None) -> pl.LazyFrame:
    files = sorted(features_dir(root, version).glob("service_date=*/part-0.parquet"))
    if not files:
        return pl.LazyFrame(schema=C.EXAMPLE_SCHEMA)
    lf = pl.scan_parquet([str(f) for f in files], hive_partitioning=False)
    have = set(lf.collect_schema().names())
    # Older versions lack v2 columns: fill them (v1 = fixed 2-min evidence age).
    fill = {"evidence_age_min": pl.lit(C.LAG.total_seconds() / 60), "freshness": pl.lit("FRESH")}
    lf = lf.select([
        (pl.col(c) if c in have else fill.get(c, pl.lit(None))).cast(t).alias(c)
        for c, t in C.EXAMPLE_SCHEMA.items()
    ])
    if splits is not None:
        lf = lf.filter(pl.col("split").is_in(list(splits)))
    return lf


# --------------------------------------------------------------------------- orchestration
def build_all(
    lake: Path,
    source: str,
    *,
    version: str = "1",
    sample_runs_frac: float = 1.0,
    seed: int = 0,
    chunk_days: int = 4,
    lag: timedelta = C.LAG,
    out_root: Path | None = None,
    log=print,
    age_max_min: float | None = None,
    context: bool = False,
    disrupted: bool = False,
    archive_evidence: bool = False,
) -> dict:
    """trim dates -> default_split -> fit_hist(train) -> build per chunk -> split -> write.

    Writes to (out_root or lake)/features/v={version}/ (the version dir is replaced) and
    saves the hist priors under .../_hist/. Returns stats.
    """
    t0 = time.time()
    lake = Path(lake)
    root = Path(out_root) if out_root is not None else lake
    dmin, dmax = trim_dates(lake, source)
    split = C.default_split(dmin, dmax)
    hist = fit_hist(lake, source, split["train"])
    base = features_dir(root, version)
    if base.exists():
        shutil.rmtree(base)
    hist.save(base / "_hist")
    stats: dict = {"date_min": dmin, "date_max": dmax, "split": split,
                   "sample_runs_frac": sample_runs_frac, "lag_min": lag.total_seconds() / 60,
                   "age_max_min": age_max_min, "context": context,
                   "disrupted": disrupted, "archive_evidence": archive_evidence}
    per_split: dict[str, int] = {}
    elig: dict[str, int] = {}
    days = [dmin + timedelta(days=i) for i in range((dmax - dmin).days + 1)]
    for i in range(0, len(days), chunk_days):
        chunk = days[i:i + chunk_days]
        tc = time.time()
        df = build_examples(lake, source, dates=(chunk[0], chunk[-1]), hist=hist, lag=lag,
                            sample_runs_frac=sample_runs_frac, seed=seed, stats=stats,
                            age_max_min=age_max_min, context=context,
                            disrupted=disrupted, archive_evidence=archive_evidence)
        df = assign_split(df, split)
        write_examples(df, root, version)
        g = df.group_by("split").agg(pl.len(), pl.col("label_eligible").sum().alias("e"))
        for s, n, e in g.iter_rows():
            per_split[s] = per_split.get(s, 0) + n
            elig[s] = elig.get(s, 0) + e
        if log:
            log(f"[features] {chunk[0]}..{chunk[-1]}: {df.height:,} rows in {time.time() - tc:.1f}s")
        del df
    stats["rows_per_split"] = per_split
    stats["eligible_per_split"] = elig
    stats["seconds"] = round(time.time() - t0, 1)
    return stats
