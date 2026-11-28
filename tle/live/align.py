"""Align RailRadar batches with NTES stop numbering before they reach the lake (integrator, C39).

Why: the model and the next-day scorer use NTES numbering, where `seq` counts the train's
halts only (12806: LPI=1, SC=3, BZA=13, VSKP=25). RailRadar's `sequence` counts every station
on the route, halts or not (12806: BZA=65 of 123). Checked against real responses 2026-11-28.

Rules
  * schedule_rev keeps halts only (the adapter already drops non-halting stops) and is
    renumbered 1..N in route order, so it matches NTES numbering.
  * observation / exception `seq` is re-derived from the station code against that run's
    schedule. A station board carries no timetable, so for a run with no schedule yet we
    borrow the timetable of the train's latest NTES run (pjay_live) shifted to the run's
    origin date, and write it under the live source.
  * Rows whose station can't be placed on the run's schedule are dropped (counted in the
    returned stats) — never written with a wrong seq.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path

import polars as pl

from tle.core.schema import SCHEDULE_REV
from tle.ingest.base import EventBatch
from tle.lake import scan
from tle.live.contract import SOURCE

NTES_SOURCE = "pjay_live"


def _renumber(sched: pl.DataFrame) -> pl.DataFrame:
    """Halts in route order -> seq 1..N per run (stop_kind origin/terminus re-derived)."""
    if sched.is_empty():
        return sched
    s = sched.sort("run_id", "seq").with_columns(
        (pl.int_range(pl.len()).over("run_id") + 1).cast(pl.Int16).alias("seq"),
        pl.len().over("run_id").alias("_n"))
    return s.with_columns(
        pl.when(pl.col("seq") == 1).then(pl.lit("origin"))
          .when(pl.col("seq") == pl.col("_n")).then(pl.lit("terminus"))
          .otherwise(pl.lit("passenger")).alias("stop_kind")).drop("_n")


def _lake_schedule(lake: Path, run_ids: list[str], dates: list[date]) -> pl.DataFrame:
    try:
        return (scan(lake, "schedule_rev", dates=(min(dates), max(dates)), sources=[SOURCE])
                .filter(pl.col("run_id").is_in(run_ids)).collect())
    except Exception:  # empty lake / no live partitions yet
        return pl.DataFrame(schema=SCHEDULE_REV)


def borrow_ntes_schedule(lake: Path, train_no: str, origin: date, *, lookback_days: int = 21) -> pl.DataFrame:
    """Timetable of the train's most recent NTES run, shifted to `origin`, as a live schedule."""
    from datetime import timedelta

    try:
        hist = (scan(lake, "schedule_rev", dates=(origin - timedelta(days=lookback_days), origin),
                     sources=[NTES_SOURCE])
                .filter(pl.col("train_no") == train_no).collect())
    except Exception:
        return pl.DataFrame(schema=SCHEDULE_REV)
    if hist.is_empty():
        return pl.DataFrame(schema=SCHEDULE_REV)
    last = hist["service_date"].max()
    one = hist.filter(pl.col("service_date") == last).unique("seq", keep="first").sort("seq")
    shift = pl.duration(days=(origin - last).days)
    return one.with_columns(
        pl.lit(f"{train_no}:{origin.isoformat()}").alias("run_id"),
        pl.lit(origin).alias("service_date"),
        (pl.col("sched_arr") + shift).alias("sched_arr"),
        (pl.col("sched_dep") + shift).alias("sched_dep"),
        pl.lit(SOURCE).alias("source"),
    ).select(list(SCHEDULE_REV))


def align_batch(batch: EventBatch, lake: Path) -> tuple[EventBatch, dict]:
    """Return a batch with NTES-style seq numbers, plus stats {borrowed, dropped_obs, ...}."""
    stats = {"renumbered_runs": 0, "borrowed": 0, "no_schedule_runs": 0, "dropped_obs": 0}
    out = EventBatch(source=batch.source)
    sched = _renumber(batch.get("schedule_rev"))
    stats["renumbered_runs"] = sched["run_id"].n_unique() if sched.height else 0
    obs, exc = batch.get("observation"), batch.get("exception")

    # Runs referenced by events but without a schedule in this batch: lake, else borrow NTES.
    need = sorted((set(obs["run_id"].to_list()) | set(exc["run_id"].to_list()))
                  - set(sched["run_id"].to_list()))
    known = sched
    if need:
        dates = [date.fromisoformat(r.split(":", 1)[1]) for r in need]
        have = _lake_schedule(lake, need, dates)
        known = pl.concat([known, have], how="vertical_relaxed") if have.height else known
        for rid in sorted(set(need) - set(have["run_id"].to_list())):
            tno, d = rid.split(":", 1)
            b = borrow_ntes_schedule(lake, tno, date.fromisoformat(d))
            if b.is_empty():
                stats["no_schedule_runs"] += 1
                continue
            stats["borrowed"] += 1
            sched = pl.concat([sched, b], how="vertical_relaxed")
            known = pl.concat([known, b], how="vertical_relaxed")

    station_seq = (known.select("run_id", "station", "seq").drop_nulls()
                   .unique(["run_id", "station"], keep="first"))
    if obs.height:
        n0 = obs.height
        obs = (obs.drop("seq").join(station_seq, on=["run_id", "station"], how="inner")
                  .filter(pl.col("event").is_in(["ARR", "DEP"])))
        stats["dropped_obs"] = n0 - obs.height
    if exc.height:   # route-sequence bounds can't be trusted after renumbering: whole-run only
        exc = exc.with_columns(pl.lit(None, dtype=pl.Int16).alias("from_seq"),
                               pl.lit(None, dtype=pl.Int16).alias("to_seq"))
    if sched.height:
        out.put("schedule_rev", sched)
    if obs.height:
        out.put("observation", obs)
    if exc.height:
        out.put("exception", exc)
    return out, stats


__all__ = ["align_batch", "borrow_ntes_schedule"]
