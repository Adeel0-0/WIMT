"""Validation of canonical event batches (design §09).

Two kinds of problem:
  * row-level  -> the row moves to `quarantine[table]` with a `_reason`
                  (several problems are joined with ";").
  * run-level  -> a row in `run_flags` (run_id, service_date, flag, detail); rows are kept.
  * actual-level label rule (C29) -> implausible reported arrivals keep their row but get
                  `label_eligible = False`; their runs get a `delay_spike` run flag.

Everything is vectorised Polars. Run flags are computed on the *clean* frames.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import polars as pl

from tle.core.schema import conform
from tle.ingest.base import EventBatch

VALIDATED = ("schedule_rev", "observation", "actual", "exception")
RUN_FLAGS_SCHEMA = {"run_id": pl.Utf8, "service_date": pl.Date, "flag": pl.Utf8, "detail": pl.Utf8}
RUN_FLAGS = ("sched_backwards", "actual_backwards", "delay_mismatch", "no_actuals", "exception_with_actuals",
             "delay_spike")

# Actual-level label rule (card C29, thresholds from reports/data_fixes.md, pjay_live 10-10..11-25).
# A reported arrival is NOT label-eligible when its delay is implausible given the run's other
# reported times. Delay of a neighbouring event = previous / next reported ARR or DEP delay of the
# same run in (seq, ARR<DEP) order. Data is never deleted; only `label_eligible` is cleared.
#   spike           delay jumps up >= SPIKE_MIN vs the previous reported event AND falls back by
#                   >= SPIKE_MIN at the next one (p99.99 of one-segment recovery is 77 min).
#   terminal_jump   last reported event of the run and the delay jumps up >= TERMINAL_JUMP_MIN
#                   with nothing later to confirm it (67256:2026-11-20 at BZA, +786 min; next-day
#                   stamps of ~+1440 min). Last reported events are 7.9% of arrivals but 38.5% of
#                   jumps >= 360 min, so most such jumps are artefacts.
#   time_inversion  the arrival time is more than INVERSION_MIN after the NEXT reported event of
#                   the run (reported after the train had already moved on).
SPIKE_MIN = 120
TERMINAL_JUMP_MIN = 360
INVERSION_MIN = 30
SPIKE_REASONS = ("spike", "terminal_jump", "time_inversion")

_EVENT_ORDER = {"ARR": 0, "DEP": 1}


@dataclass
class ValidationResult:
    clean: EventBatch
    quarantine: dict[str, pl.DataFrame]  # canonical cols + "_reason"
    run_flags: pl.DataFrame  # run_id, service_date, flag, detail
    params: dict = field(default_factory=dict)  # thresholds used (for the audit)


# --------------------------------------------------------------------------- row rules

def _reason(cond: pl.Expr, label: str) -> pl.Expr:
    return pl.when(cond).then(pl.lit(label))


def _dup(keys: list[str]) -> pl.Expr:
    """True for every non-first occurrence of a fully non-null key (keep first)."""
    all_present = pl.all_horizontal([pl.col(k).is_not_null() for k in keys])
    return all_present & ~pl.struct(keys).is_first_distinct()


def _out_of_range(col: str, lo: int, hi: int) -> pl.Expr:
    c = pl.col(col)
    return c.is_not_null() & ((c < lo) | (c > hi))


def _row_rules(table: str, lo: int, hi: int) -> list[pl.Expr]:
    if table == "schedule_rev":
        missing = pl.any_horizontal([pl.col(c).is_null() for c in ("run_id", "seq", "station")])
        return [
            _reason(missing, "missing_key"),
            _reason(_dup(["run_id", "seq"]), "duplicate"),
            _reason((pl.col("sched_dep") < pl.col("sched_arr")).fill_null(False), "sched_dep_before_arr"),
        ]
    if table == "observation":
        return [
            _reason(pl.col("occurred_at").is_null(), "missing_time"),
            _reason(_out_of_range("delay_min", lo, hi), "delay_out_of_range"),
            _reason(_dup(["event_id"]), "duplicate"),
        ]
    if table == "actual":
        return [
            _reason(_dup(["run_id", "seq"]), "duplicate"),
            _reason(_out_of_range("arr_delay_min", lo, hi) | _out_of_range("dep_delay_min", lo, hi),
                    "delay_out_of_range"),
        ]
    if table == "exception":
        missing = pl.col("run_id").is_null() | pl.col("kind").is_null()
        return [_reason(missing, "missing_key")]
    return []


def _split(df: pl.DataFrame, table: str, lo: int, hi: int) -> tuple[pl.DataFrame, pl.DataFrame]:
    rules = _row_rules(table, lo, hi)
    reason = pl.concat_str(rules, separator=";", ignore_nulls=True)
    tagged = df.with_columns(_reason=pl.when(reason.str.len_chars() > 0).then(reason))
    bad = tagged["_reason"].is_not_null()
    clean = tagged.filter(~bad).drop("_reason")
    quarantined = tagged.filter(bad)
    return clean, quarantined


# --------------------------------------------------------------------------- run flags

def _empty_flags() -> pl.DataFrame:
    return pl.DataFrame(schema=RUN_FLAGS_SCHEMA)


def _flag_frame(df: pl.DataFrame, flag: str, detail: pl.Expr) -> pl.DataFrame:
    return df.select(
        pl.col("run_id").cast(pl.Utf8),
        pl.col("service_date").cast(pl.Date),
        pl.lit(flag, dtype=pl.Utf8).alias("flag"),
        detail.cast(pl.Utf8).alias("detail"),
    )


def _sched_backwards(sched: pl.DataFrame) -> pl.DataFrame:
    """Next stop's first time (arr, else dep) earlier than previous stop's last time (dep, else arr)."""
    s = (
        sched.filter(pl.col("run_id").is_not_null() & pl.col("seq").is_not_null())
        .sort("run_id", "seq")
        .with_columns(
            first=pl.coalesce("sched_arr", "sched_dep"),
            last=pl.coalesce("sched_dep", "sched_arr"),
        )
        .with_columns(prev_last=pl.col("last").shift(1).over("run_id"))
        .with_columns(bad=(pl.col("first") < pl.col("prev_last")).fill_null(False))
    )
    g = (
        s.group_by("run_id")
        .agg(pl.col("service_date").first(), pl.col("bad").sum().alias("n"))
        .filter(pl.col("n") > 0)
    )
    return _flag_frame(g, "sched_backwards", pl.col("n"))


def _actual_backwards(obs: pl.DataFrame) -> pl.DataFrame:
    """Observed ARR/DEP times decreasing along (seq, ARR<DEP)."""
    o = (
        obs.filter(pl.col("event").is_in(list(_EVENT_ORDER)) & pl.col("occurred_at").is_not_null()
                   & pl.col("run_id").is_not_null() & pl.col("seq").is_not_null())
        .with_columns(ev_ord=pl.col("event").replace_strict(_EVENT_ORDER, return_dtype=pl.Int8))
        .sort("run_id", "seq", "ev_ord")
        .with_columns(prev=pl.col("occurred_at").shift(1).over("run_id"))
        .with_columns(bad=(pl.col("occurred_at") < pl.col("prev")).fill_null(False))
    )
    g = (
        o.group_by("run_id")
        .agg(pl.col("service_date").first(), pl.col("bad").sum().alias("n"))
        .filter(pl.col("n") > 0)
    )
    return _flag_frame(g, "actual_backwards", pl.col("n"))


def delay_mismatch_rows(obs: pl.DataFrame, sched: pl.DataFrame, tol_min: float) -> pl.DataFrame:
    """Per observation: `comparable` (has delay, time and a matching scheduled time) and `mismatch`.

    Scheduled time of the same event: ARR -> sched_arr, DEP -> sched_dep,
    other events (PASS/POS) -> sched_dep else sched_arr.
    """
    s = (
        sched.filter(pl.col("run_id").is_not_null() & pl.col("seq").is_not_null())
        .unique(["run_id", "seq"], keep="first", maintain_order=True)
        .select("run_id", "seq", "sched_arr", "sched_dep")
    )
    j = obs.join(s, on=["run_id", "seq"], how="left")
    sched_t = (
        pl.when(pl.col("event") == "ARR").then(pl.col("sched_arr"))
        .when(pl.col("event") == "DEP").then(pl.col("sched_dep"))
        .otherwise(pl.coalesce("sched_dep", "sched_arr"))
    )
    implied = (pl.col("occurred_at") - sched_t).dt.total_seconds() / 60.0
    j = j.with_columns(implied_delay=implied)
    return j.with_columns(
        comparable=pl.col("implied_delay").is_not_null() & pl.col("delay_min").is_not_null(),
    ).with_columns(
        mismatch=(pl.col("comparable") & ((pl.col("implied_delay") - pl.col("delay_min")).abs() > tol_min)),
    )


def _delay_mismatch(obs: pl.DataFrame, sched: pl.DataFrame, tol: float) -> pl.DataFrame:
    rows = delay_mismatch_rows(obs, sched, tol)
    g = (
        rows.filter(pl.col("run_id").is_not_null())
        .group_by("run_id")
        .agg(pl.col("service_date").first(), pl.col("mismatch").sum().alias("n"))
        .filter(pl.col("n") > 0)
    )
    return _flag_frame(g, "delay_mismatch", pl.col("n"))


def _no_actuals(sched: pl.DataFrame, obs: pl.DataFrame, act: pl.DataFrame, exc: pl.DataFrame) -> pl.DataFrame:
    """Run has a schedule but no observation, no actual time, and no exception."""
    runs = (
        sched.filter(pl.col("run_id").is_not_null())
        .group_by("run_id").agg(pl.col("service_date").first())
    )
    seen = pl.concat([
        obs.select("run_id"),
        act.filter(pl.col("act_arr").is_not_null() | pl.col("act_dep").is_not_null()).select("run_id"),
        exc.select("run_id"),
    ]).drop_nulls().unique()
    g = runs.join(seen, on="run_id", how="anti")
    return _flag_frame(g, "no_actuals", pl.lit(None, dtype=pl.Utf8))


def _exception_with_actuals(obs: pl.DataFrame, exc: pl.DataFrame) -> pl.DataFrame:
    cancelled = exc.filter(pl.col("kind") == "cancelled").select("run_id").unique()
    g = (
        obs.join(cancelled, on="run_id", how="semi")
        .group_by("run_id").agg(pl.col("service_date").first(), pl.len().alias("n"))
    )
    return _flag_frame(g, "exception_with_actuals", pl.col("n"))


# --------------------------------------------------------------------------- actual-level rule

def actual_spike_rows(
    act: pl.DataFrame,
    *,
    spike_min: int = SPIKE_MIN,
    terminal_jump_min: int = TERMINAL_JUMP_MIN,
    inversion_min: int = INVERSION_MIN,
) -> pl.DataFrame:
    """Arrivals whose reported delay is implausible. Returns run_id, seq, spike_reason
    (one of SPIKE_REASONS; several joined by ";"), jump_in, jump_out (minutes).

    Uses ARR/DEP times whose reported flag is True or null (null = archive without a flag);
    NTES-filled (False) times are ignored. Runs are processed independently (vectorised).
    """
    base = act.select("run_id", "seq", "act_arr", "act_dep", "arr_reported", "dep_reported",
                      "arr_delay_min", "dep_delay_min")
    arr = base.filter(pl.col("arr_reported").fill_null(True) & pl.col("act_arr").is_not_null()
                      & pl.col("arr_delay_min").is_not_null()).select(
        "run_id", "seq", pl.lit(0, dtype=pl.Int8).alias("_rk"), pl.col("act_arr").alias("_t"),
        pl.col("arr_delay_min").alias("_d"))
    dep = base.filter(pl.col("dep_reported").fill_null(True) & pl.col("act_dep").is_not_null()
                      & pl.col("dep_delay_min").is_not_null()).select(
        "run_id", "seq", pl.lit(1, dtype=pl.Int8).alias("_rk"), pl.col("act_dep").alias("_t"),
        pl.col("dep_delay_min").alias("_d"))
    # Per stop: first (ARR else DEP) and last (DEP else ARR) usable delay; neighbours are the
    # previous / next STOP with a usable time (the same stop's departure is not a neighbour).
    stops = (
        pl.concat([arr, dep]).filter(pl.col("run_id").is_not_null() & pl.col("seq").is_not_null())
        .sort("run_id", "seq", "_rk")
        .group_by("run_id", "seq", maintain_order=True)
        .agg(pl.col("_d").first().alias("_fd"), pl.col("_t").first().alias("_ft"),
             pl.col("_d").last().alias("_ld"))
        .with_columns(
            pl.col("_ld").shift(1).over("run_id").alias("_pd"),
            pl.col("_fd").shift(-1).over("run_id").alias("_nd"),
            pl.col("_ft").shift(-1).over("run_id").alias("_nt"),
        )
        .select("run_id", "seq", "_pd", "_nd", "_nt")
    )
    ev = (
        arr.join(stops, on=["run_id", "seq"], how="inner")
        .with_columns((pl.col("_d") - pl.col("_pd")).alias("jump_in"),
                      (pl.col("_d") - pl.col("_nd")).alias("jump_out"))
    )
    spike = (pl.col("jump_in") >= spike_min) & (pl.col("jump_out") >= spike_min)
    term = pl.col("_nd").is_null() & (pl.col("jump_in") >= terminal_jump_min)
    inv = pl.col("_t") > pl.col("_nt") + pl.duration(minutes=inversion_min)
    reason = pl.concat_str([
        pl.when(spike.fill_null(False)).then(pl.lit("spike")),
        pl.when(term.fill_null(False)).then(pl.lit("terminal_jump")),
        pl.when(inv.fill_null(False)).then(pl.lit("time_inversion")),
    ], separator=";", ignore_nulls=True)
    return (
        ev.with_columns(reason.alias("spike_reason"))
        .filter(pl.col("spike_reason").str.len_chars() > 0)
        .select("run_id", "seq", "spike_reason", "jump_in", "jump_out")
    )


def apply_spike_rule(act: pl.DataFrame, **kw) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Clear `label_eligible` on spiky arrivals (rows kept, order kept). Returns (actual, spikes)."""
    sp = actual_spike_rows(act, **kw)
    if sp.height == 0:
        return act, sp
    out = (
        act.join(sp.select("run_id", "seq", pl.lit(True).alias("_spk")), on=["run_id", "seq"],
                 how="left", maintain_order="left")
        .with_columns(pl.when(pl.col("_spk").fill_null(False)).then(pl.lit(False))
                      .otherwise(pl.col("label_eligible")).alias("label_eligible"))
        .drop("_spk")
    )
    return out, sp


def _delay_spike(spikes: pl.DataFrame, act: pl.DataFrame) -> pl.DataFrame:
    if spikes.height == 0:
        return _empty_flags()
    sd = act.group_by("run_id").agg(pl.col("service_date").first())
    g = (spikes.join(sd, on="run_id", how="left").group_by("run_id")
         .agg(pl.col("service_date").first(), pl.len().alias("n"),
              pl.col("spike_reason").unique().sort().str.join(",").alias("why")))
    return _flag_frame(g, "delay_spike", pl.format("{} ({})", pl.col("n"), pl.col("why")))


# --------------------------------------------------------------------------- entry point

def validate(
    batch: EventBatch,
    *,
    delay_min_range: tuple[int, int] = (-180, 1440),
    mismatch_tol_min: float = 1,
) -> ValidationResult:
    lo, hi = delay_min_range
    clean = EventBatch(source=batch.source)
    quarantine: dict[str, pl.DataFrame] = {}

    for table, df in batch.frames.items():
        if table not in VALIDATED:
            clean.frames[table] = df
    for table in VALIDATED:
        df = conform(batch.get(table), table)
        c, q = _split(df, table, lo, hi)
        if table in batch.frames:
            clean.frames[table] = c
        quarantine[table] = q

    sched, obs = clean.get("schedule_rev"), clean.get("observation")
    act, exc = clean.get("actual"), clean.get("exception")
    act, spikes = apply_spike_rule(act)
    if "actual" in batch.frames:
        clean.frames["actual"] = act
    flags = pl.concat([
        _empty_flags(),
        _sched_backwards(sched),
        _actual_backwards(obs),
        _delay_mismatch(obs, sched, mismatch_tol_min),
        _no_actuals(sched, obs, act, exc),
        _exception_with_actuals(obs, exc),
        _delay_spike(spikes, act),
    ]).sort("flag", "run_id")

    return ValidationResult(
        clean=clean,
        quarantine=quarantine,
        run_flags=flags,
        params={"delay_min_range": (lo, hi), "mismatch_tol_min": mismatch_tol_min,
                "spike_min": SPIKE_MIN, "terminal_jump_min": TERMINAL_JUMP_MIN,
                "inversion_min": INVERSION_MIN},
    )


__all__ = ["ValidationResult", "validate", "delay_mismatch_rows", "RUN_FLAGS", "actual_spike_rows",
           "apply_spike_rule", "SPIKE_MIN", "TERMINAL_JUMP_MIN", "INVERSION_MIN"]
