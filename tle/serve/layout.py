"""Corridor schematic layout (card C15).

Offsets: cumulative scheduled running minutes between consecutive corridor stations.
  * Segment (a, b): mean of the segment graph's directional medians sched_run_min_med for
    a->b and b->a (whichever exist; e.g. EE->BZA 75 vs BZA->EE 49 because of padding into BZA).
  * Fallback when neither edge exists: median scheduled minutes (DEP at the first-called of the
    two -> ARR at the other) over runs in the replay window that call at both.
  * Last resort: 10 min.
Positions: a run's position is interpolated between its last passed and next corridor stops on
the scheduled-time axis (see `position`). It is inferred, never measured.
"""
from __future__ import annotations

import polars as pl

from tle.serve.contract import CorridorStation

DEFAULT_SEGMENT_MIN = 10.0
MOVING_CAP = 0.95   # a moving train is never drawn at the next station before it is reported there


def _fallback_minutes(sched: pl.DataFrame, a: str, b: str) -> float | None:
    s = sched.filter(pl.col("station").is_in([a, b])).select("run_id", "seq", "station", "sched_arr", "sched_dep")
    if s.height == 0:
        return None
    sa = s.filter(pl.col("station") == a)
    sb = s.filter(pl.col("station") == b)
    j = sa.join(sb, on="run_id", suffix="_b")
    if j.height == 0:
        return None
    first_a = pl.col("seq") < pl.col("seq_b")
    m = j.select(
        pl.when(first_a)
        .then(pl.col("sched_arr_b") - pl.coalesce("sched_dep", "sched_arr"))
        .otherwise(pl.col("sched_arr") - pl.coalesce("sched_dep_b", "sched_arr_b"))
        .dt.total_seconds().alias("s")
    ).filter(pl.col("s") > 0)["s"].median()
    return None if m is None else float(m) / 60.0


def corridor_layout(stations: list[str], nodes: pl.DataFrame | None, edges: pl.DataFrame | None,
                    sched: pl.DataFrame) -> list[CorridorStation]:
    med: dict[tuple[str, str], float] = {}
    if edges is not None and edges.height:
        e = edges.filter(pl.col("from_station").is_in(stations) & pl.col("to_station").is_in(stations))
        for f, t, m in e.select("from_station", "to_station", "sched_run_min_med").iter_rows():
            if m is not None and m == m:
                med[(f, t)] = float(m)
    junction: dict[str, bool] = {}
    if nodes is not None and nodes.height:
        n = nodes.filter(pl.col("station").is_in(stations))
        junction = dict(zip(n["station"].to_list(), n["is_junction"].to_list()))
    out, off = [], 0.0
    for i, s in enumerate(stations):
        if i > 0:
            a = stations[i - 1]
            vals = [med[k] for k in ((a, s), (s, a)) if k in med]
            seg = sum(vals) / len(vals) if vals else _fallback_minutes(sched, a, s)
            off += seg if seg is not None and seg > 0 else DEFAULT_SEGMENT_MIN
        out.append(CorridorStation(station=s, offset_min=round(off, 2), is_junction=bool(junction.get(s, False))))
    return out


def position(off_prev: float, off_next: float, sched_prev_dep_ms: int | None, sched_next_arr_ms: int | None,
             t_equiv_ms: int | None, moving: bool) -> float:
    """Interpolated corridor offset between two corridor stops.

    t_equiv = the scheduled-time-axis instant the train corresponds to: the scheduled time of
    its last evidence event, plus the time elapsed since that event if it was a departure.
    fraction = (t_equiv - sched DEP at prev) / (sched ARR at next - sched DEP at prev),
    clipped to [0, 1] and to MOVING_CAP while moving. Unknown times -> at the previous stop.
    """
    if None in (sched_prev_dep_ms, sched_next_arr_ms, t_equiv_ms) or sched_next_arr_ms <= sched_prev_dep_ms:
        return off_prev
    f = (t_equiv_ms - sched_prev_dep_ms) / (sched_next_arr_ms - sched_prev_dep_ms)
    f = min(max(f, 0.0), MOVING_CAP if moving else 1.0)
    return off_prev + f * (off_next - off_prev)
