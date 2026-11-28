"""Validation of canonical event batches (design §09).

Two kinds of problem:
  * row-level  -> the row moves to `quarantine[table]` with a `_reason`
                  (several problems are joined with ";").
  * run-level  -> a row in `run_flags` (run_id, service_date, flag, detail); rows are kept.

Everything is vectorised Polars. Run flags are computed on the *clean* frames.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import polars as pl

from tle.core.schema import conform
from tle.ingest.base import EventBatch

VALIDATED = ("schedule_rev", "observation", "actual", "exception")
RUN_FLAGS_SCHEMA = {"run_id": pl.Utf8, "service_date": pl.Date, "flag": pl.Utf8, "detail": pl.Utf8}
RUN_FLAGS = ("sched_backwards", "actual_backwards", "delay_mismatch", "no_actuals", "exception_with_actuals")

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
    flags = pl.concat([
        _empty_flags(),
        _sched_backwards(sched),
        _actual_backwards(obs),
        _delay_mismatch(obs, sched, mismatch_tol_min),
        _no_actuals(sched, obs, act, exc),
        _exception_with_actuals(obs, exc),
    ]).sort("flag", "run_id")

    return ValidationResult(
        clean=clean,
        quarantine=quarantine,
        run_flags=flags,
        params={"delay_min_range": (lo, hi), "mismatch_tol_min": mismatch_tol_min},
    )


__all__ = ["ValidationResult", "validate", "delay_mismatch_rows", "RUN_FLAGS"]
