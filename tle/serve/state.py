"""In-memory replay state for the serving engine (card C15).

Loads the replay window once (schedule, reported observations, exceptions, network graph) and
indexes it per run so the engine can answer "what was known at instant `at`" in microseconds.

Point-in-time rules (same as training, tle/features/build.py):
  * Evidence = observations with reported == True and event in (ARR, DEP).
  * An observation is usable at `at` iff occurred_at + LAG <= at (contract LAG = 2 min).
    With `use_available_at=True` (live mode, tle/live/contract.py) it is usable iff
    max(occurred_at + LAG, available_at) <= at; per run the availability is a running maximum
    in evidence order, because each evidence row's features depend on the rows before it.
  * The evidence sequence (d_last, d_prev, n_reported_so_far, dwell_over_min, ...) is computed
    once with the SHARED builder function `evidence_sequence`; every row only depends on rows
    before it, so the usable prefix at `at` is exactly what was known then.
  * The `actual` table is NOT loaded: it is assembled after the run and is hindsight. Shown
    actual times come from reported observations usable by `at`.
  * Exceptions: only kind in (cancelled, diverted) are used and are treated as known from the
    start of service (the lake's available_at is a batch publish time, not a real notice time).
    Other kinds (incomplete, partially_cancelled, not_started) are hindsight labels: ignored.
"""
from __future__ import annotations

import time

from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
import polars as pl

from tle.features import contract as FC
from tle.features.build import evidence_sequence, run_info
from tle.lake import scan

EXCEPTION_KINDS = ("cancelled", "diverted")
LAG_MS = int(FC.LAG.total_seconds() * 1000)
UTC = timezone.utc


def to_utc(t: datetime) -> datetime:
    return t.replace(tzinfo=UTC) if t.tzinfo is None else t.astimezone(UTC)


def epoch_ms(t: datetime) -> int:
    return int(round(to_utc(t).timestamp() * 1000))


def from_ms(ms: int | float | None) -> datetime | None:
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000.0, tz=UTC)


@dataclass
class RunMeta:
    run_id: str
    train_no: str
    train_name: str | None
    category: str | None
    service_date: date
    stops_total: int
    last_seq: int
    t_first_ms: int | None
    t_last_ms: int | None
    exception: str | None


class LakeState:
    """Replay-window data, indexed per run. Immutable after construction."""

    def __init__(self, lake: Path, source: str, load_days: tuple[date, date], *, log=None,
                 use_available_at: bool = False):
        t0 = time.perf_counter()
        self.lake, self.source, self.load_days = Path(lake), source, load_days
        self.use_available_at = use_available_at
        obs_cols = ["run_id", "seq", "event", "occurred_at", "delay_min"]
        if use_available_at:
            obs_cols.append("available_at")
        src = [source]
        sched = (
            scan(self.lake, "schedule_rev", dates=load_days, sources=src)
            .select("run_id", "train_no", "service_date", "seq", "station", "sched_arr", "sched_dep",
                    "category", "train_name")
            .filter(pl.col("run_id").is_not_null() & pl.col("seq").is_not_null())
            .unique(["run_id", "seq"], keep="first", maintain_order=True)
            .sort("run_id", "seq")
            .collect()
        )
        obs = (
            scan(self.lake, "observation", dates=load_days, sources=src)
            .filter(pl.col("reported").fill_null(False) & pl.col("event").is_in(["ARR", "DEP"])
                    & pl.col("occurred_at").is_not_null())
            .select(obs_cols)
            .collect()
        )
        exc = (
            scan(self.lake, "exception", dates=load_days, sources=src)
            .filter(pl.col("kind").is_in(list(EXCEPTION_KINDS)))
            .select("run_id", "kind").unique("run_id", keep="first").collect()
        )
        self.sched = sched
        ri = run_info(sched)

        # Shared evidence sequence (training code), then run_info columns for issuing.
        ev = evidence_sequence(obs, sched).join(ri, on="run_id", how="left")
        # Issuable evidence: same filter as the builder (delay and scheduled issue time known).
        self.ev = (ev.filter(pl.col("d_last").is_not_null() & pl.col("sched_issue").is_not_null())
                   .sort("run_id", "occurred_at", "seq", "_rk", maintain_order=True))
        # All reported obs (for shown actual times / completion), sorted per run by time.
        self.obs = obs.join(sched.select("run_id", "seq", "station"), on=["run_id", "seq"], how="inner") \
                      .sort("run_id", "occurred_at", "seq")

        self.sched_idx = _ranges(self.sched["run_id"])
        self.ev_idx = _ranges(self.ev["run_id"])
        self.obs_idx = _ranges(self.obs["run_id"])
        if use_available_at:
            self.ev_avail = _live_avail(self.ev)
            self.obs_avail = _live_avail(self.obs)
        else:
            self.ev_avail = (self.ev["occurred_at"].dt.epoch("ms").to_numpy() + LAG_MS).astype(np.int64)
            self.obs_avail = (self.obs["occurred_at"].dt.epoch("ms").to_numpy() + LAG_MS).astype(np.int64)
        # Compact numpy columns for fast scalar access (python object lists would cost ~2 GB).
        self._ev_seq = self.ev["seq"].to_numpy()
        self._ev_dep = (self.ev["event"] == "DEP").to_numpy()
        self._ev_station = self.ev["station"]
        self._ev_d = self.ev["d_last"].to_numpy()
        self._ev_occ = self.ev["occurred_at"].dt.epoch("ms").to_numpy()
        self._ev_si = self.ev["sched_issue"].dt.epoch("ms").to_numpy()
        self._obs_seq = self.obs["seq"].to_numpy()
        self._obs_dep = (self.obs["event"] == "DEP").to_numpy()
        self._obs_occ = self.obs["occurred_at"].dt.epoch("ms").to_numpy()

        # Run metadata.
        exc_map = dict(zip(exc["run_id"].to_list(), exc["kind"].to_list()))
        tt = (sched.group_by("run_id").agg(
            pl.col("train_name").drop_nulls().first(),
            pl.coalesce("sched_dep", "sched_arr").min().dt.epoch("ms").alias("t_first"),
            pl.coalesce("sched_arr", "sched_dep").max().dt.epoch("ms").alias("t_last"),
        ).join(ri, on="run_id", how="left"))
        self.runs: dict[str, RunMeta] = {}
        for r in tt.iter_rows(named=True):
            self.runs[r["run_id"]] = RunMeta(
                r["run_id"], r["train_no"], r["train_name"], r["category"], r["service_date"],
                int(r["stops_total"]), int(r["last_seq"]), r["t_first"], r["t_last"], exc_map.get(r["run_id"]))
        self.by_train: dict[tuple[str, date], str] = {
            (m.train_no, m.service_date): rid for rid, m in self.runs.items()}

        # Station index (for boards / corridor candidates): rows sorted by station, sched time.
        self.by_station = {
            k[0]: g for k, g in sched.select(
                "station", "run_id", "seq", "sched_arr", "sched_dep",
                pl.coalesce("sched_arr", "sched_dep").dt.epoch("ms").alias("t_ms"),
            ).sort("station", "t_ms").partition_by("station", as_dict=True, maintain_order=True).items()
        }
        self.load_seconds = time.perf_counter() - t0
        if log:
            log(f"[serve] state: {len(self.runs):,} runs, {sched.height:,} stops, "
                f"{self.ev.height:,} evidence rows in {self.load_seconds:.1f}s")

    # ------------------------------------------------------------------ per-run access
    def sched_range(self, run_id: str) -> tuple[int, int]:
        return self.sched_idx.get(run_id, (0, 0))

    def stops(self, run_id: str) -> list[dict]:
        s, n = self.sched_range(run_id)
        return self.sched.slice(s, n).select("seq", "station", "sched_arr", "sched_dep").to_dicts()

    def evidence_index(self, run_id: str, at_ms: int) -> int | None:
        """Global row index (into self.ev) of the run's latest evidence usable at at_ms."""
        s, n = self.ev_idx.get(run_id, (0, 0))
        if n == 0:
            return None
        k = int(np.searchsorted(self.ev_avail[s:s + n], at_ms, side="right"))
        return s + k - 1 if k > 0 else None

    def evidence_rows(self, run_id: str, at_ms: int) -> list[int]:
        """All usable evidence row indices (oldest first) of a run at at_ms."""
        s, n = self.ev_idx.get(run_id, (0, 0))
        if n == 0:
            return []
        k = int(np.searchsorted(self.ev_avail[s:s + n], at_ms, side="right"))
        return list(range(s, s + k))

    def ev_value(self, i: int, col: str):
        if col == "seq":
            return int(self._ev_seq[i])
        if col == "event":
            return "DEP" if self._ev_dep[i] else "ARR"
        if col == "station":
            return self._ev_station[int(i)]
        if col == "d_last":
            return float(self._ev_d[i])
        if col == "occurred_at":
            return from_ms(int(self._ev_occ[i]))
        if col == "sched_issue":
            return from_ms(int(self._ev_si[i]))
        raise KeyError(col)

    def ev_run_start(self, run_id: str) -> int:
        return self.ev_idx.get(run_id, (0, 0))[0]

    def known_times(self, run_id: str, at_ms: int) -> dict[int, dict[str, datetime]]:
        """seq -> {"ARR": t, "DEP": t} of reported observations usable at at_ms (first report)."""
        s, n = self.obs_idx.get(run_id, (0, 0))
        out: dict[int, dict[str, datetime]] = {}
        if n == 0:
            return out
        k = int(np.searchsorted(self.obs_avail[s:s + n], at_ms, side="right"))
        for i in range(s, s + k):
            ev = "DEP" if self._obs_dep[i] else "ARR"
            d = out.setdefault(int(self._obs_seq[i]), {})
            if ev not in d:
                d[ev] = from_ms(int(self._obs_occ[i]))
        return out


def _live_avail(df: pl.DataFrame) -> np.ndarray:
    """Per-row availability (epoch ms) for live data: max(occurred_at + LAG, available_at),
    then a running max per run in the frame's order (sorted by run_id, occurred_at), so the
    arrays stay sorted within each run (searchsorted) and a row never becomes usable before
    the rows it follows. A null available_at falls back to occurred_at + LAG."""
    if df.height == 0:
        return np.zeros(0, dtype=np.int64)
    occ = pl.col("occurred_at").dt.epoch("ms") + LAG_MS
    av = pl.max_horizontal(occ, pl.col("available_at").dt.epoch("ms"))
    out = df.select(av.cum_max().over("run_id").alias("_a"))["_a"]
    return out.to_numpy().astype(np.int64)


def _ranges(col: pl.Series) -> dict[str, tuple[int, int]]:
    """value -> (start, length) for a column sorted by value."""
    if col.len() == 0:
        return {}
    rle = col.rle()
    vals = rle.struct.field("value").to_list()
    lens = rle.struct.field("len").to_list()
    out, s = {}, 0
    for v, n in zip(vals, lens):
        out[v] = (s, n)
        s += n
    return out


__all__ = ["LakeState", "RunMeta", "to_utc", "epoch_ms", "from_ms"]
