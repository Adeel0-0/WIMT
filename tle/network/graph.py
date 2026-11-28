"""Segment graph: directed consecutive scheduled stops aggregated over runs (design §9.5).

Edges are (from_station -> to_station) pairs that appear as consecutive scheduled stops of a
run. Only *reported* observations feed the actual-time statistics; schedule-only stats come
from schedule_rev. Everything here is descriptive (what the data supports), not a claim
about track layout: two edges sharing stations do not imply a shared single line.
"""
from __future__ import annotations

from collections import deque
from datetime import date, timedelta
from pathlib import Path

import polars as pl

from tle.lake import scan

NETWORK_DIR = ("ref", "network")
NODES_FILE = "nodes.parquet"
EDGES_FILE = "edges.parquet"

EDGE_COLS = [
    "from_station", "to_station", "n_runs", "n_trains", "sched_run_min_med",
    "act_run_min_p10", "act_run_min_med", "n_act", "delay_gain_med",
    "min_headway_min_p05", "n_headway",
]
NODE_COLS = [
    "station", "n_trains", "in_degree", "out_degree", "n_neighbours", "is_junction",
    "dwell_med", "share_reported",
]


def _minutes(expr: pl.Expr) -> pl.Expr:
    return expr.dt.total_milliseconds() / 60_000.0


def _all_dates(root: Path, source: str) -> list[date]:
    base = Path(root) / "events" / "schedule_rev"
    out = []
    for d in sorted(base.glob("service_date=*")):
        if (d / f"source={source}").exists():
            try:
                out.append(date.fromisoformat(d.name.split("=", 1)[1]))
            except ValueError:
                pass
    return out


def _chunk(root: Path, source: str, dates: list[date]) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Slim per-run-edge rows and per-run-stop rows for a set of service dates."""
    src = [source]
    sched = (
        scan(root, "schedule_rev", dates=dates, sources=src)
        .select("run_id", "train_no", "seq", "station", "sched_arr", "sched_dep")
        .filter(pl.col("station").is_not_null() & pl.col("seq").is_not_null())
        .sort("run_id", "seq")
    )
    obs = (
        scan(root, "observation", dates=dates, sources=src)
        .filter(pl.col("reported") & pl.col("event").is_in(["ARR", "DEP"]))
        .select("run_id", "seq", "event", "occurred_at", "delay_min")
        .unique(subset=["run_id", "seq", "event"], keep="first")
    )
    dep = obs.filter(pl.col("event") == "DEP").select(
        "run_id", "seq", pl.col("occurred_at").alias("dep_t"), pl.col("delay_min").alias("dep_delay"))
    arr = obs.filter(pl.col("event") == "ARR").select(
        "run_id", "seq", pl.col("occurred_at").alias("arr_t"), pl.col("delay_min").alias("arr_delay"))
    reported_stops = obs.select("run_id", "seq").unique().with_columns(pl.lit(True).alias("rep"))

    stops = (
        sched.join(reported_stops, on=["run_id", "seq"], how="left")
        .select(
            pl.col("station").cast(pl.Categorical), pl.col("train_no").cast(pl.Categorical),
            _minutes(pl.col("sched_dep") - pl.col("sched_arr")).cast(pl.Float32).alias("dwell"),
            pl.col("rep").fill_null(False),
        )
    )
    nxt = sched.with_columns(
        pl.col("station").shift(-1).over("run_id").alias("to_station"),
        pl.col("seq").shift(-1).over("run_id").alias("to_seq"),
        pl.col("sched_arr").shift(-1).over("run_id").alias("to_sched_arr"),
    ).filter(pl.col("to_station").is_not_null() & (pl.col("to_station") != pl.col("station")))
    nxt = nxt.join(dep, on=["run_id", "seq"], how="left")
    edges = (
        nxt.join(arr.rename({"seq": "to_seq"}), on=["run_id", "to_seq"], how="left")
        .select(
            pl.col("station").cast(pl.Categorical).alias("from_station"),
            pl.col("to_station").cast(pl.Categorical),
            pl.col("run_id").hash().alias("run_id"),  # only used for "different run" tests
            pl.col("train_no").cast(pl.Categorical),
            _minutes(pl.col("to_sched_arr") - pl.col("sched_dep")).cast(pl.Float32).alias("sched_run"),
            _minutes(pl.col("arr_t") - pl.col("dep_t")).cast(pl.Float32).alias("act_run"),
            (pl.col("arr_delay") - pl.col("dep_delay")).cast(pl.Float32).alias("delay_gain"),
            "dep_t",
        )
    )
    e, st = pl.collect_all([edges, stops], engine="streaming")
    return e, st


def build_segment_graph(lake, source: str, dates=None, *, chunk_days: int = 7):
    """Build (nodes, edges) from `source` in the lake at `lake`.

    `dates`: list of service_dates, an inclusive (lo, hi) tuple, or None for every date.
    Data is read in chunks of `chunk_days` service dates and reduced to slim per-run-edge
    rows before the final aggregation, so memory stays bounded.
    """
    root = Path(lake)
    if dates is None:
        all_d = _all_dates(root, source)
    elif isinstance(dates, tuple):
        lo, hi = dates
        all_d = [lo + timedelta(days=i) for i in range((hi - lo).days + 1)]
    else:
        all_d = sorted(dates)
    e_parts, s_parts = [], []
    for i in range(0, len(all_d), chunk_days):
        e, s = _chunk(root, source, all_d[i:i + chunk_days])
        e_parts.append(e)
        s_parts.append(s)
    if not e_parts:
        return (pl.DataFrame(schema={c: pl.Utf8 for c in NODE_COLS[:1]}),
                pl.DataFrame(schema={c: pl.Utf8 for c in EDGE_COLS[:2]}))
    er = pl.concat(e_parts, how="vertical")
    sr = pl.concat(s_parts, how="vertical")
    del e_parts, s_parts

    # Plausibility: drop non-positive / absurd actual run times (clock errors, bad joins).
    act_ok = pl.col("act_run").is_between(0.5, 24 * 60)
    edges = er.group_by("from_station", "to_station").agg(
        pl.len().alias("n_runs"),
        pl.col("train_no").n_unique().alias("n_trains"),
        pl.col("sched_run").filter(pl.col("sched_run") >= 0).median().alias("sched_run_min_med"),
        pl.col("act_run").filter(act_ok).quantile(0.10, interpolation="linear").alias("act_run_min_p10"),
        pl.col("act_run").filter(act_ok).median().alias("act_run_min_med"),
        act_ok.sum().alias("n_act"),
        pl.col("delay_gain").filter(act_ok).median().alias("delay_gain_med"),
    )

    # Headway: gaps between consecutive reported departures of different runs on the same
    # directed edge on the same (UTC) calendar day.
    hw = (
        er.filter(pl.col("dep_t").is_not_null())
        .select("from_station", "to_station", "run_id", "dep_t", pl.col("dep_t").dt.date().alias("day"))
        .sort("from_station", "to_station", "day", "dep_t")
        .with_columns(
            _minutes(pl.col("dep_t") - pl.col("dep_t").shift(1)).over("from_station", "to_station", "day").alias("gap"),
            (pl.col("run_id") != pl.col("run_id").shift(1)).over("from_station", "to_station", "day").alias("diff_run"),
        )
        .filter(pl.col("gap").is_not_null() & pl.col("diff_run"))
        .group_by("from_station", "to_station")
        .agg(
            pl.col("gap").quantile(0.05, interpolation="linear").alias("min_headway_min_p05"),
            pl.len().alias("n_headway"),
        )
    )
    del er
    f64 = ["sched_run_min_med", "act_run_min_p10", "act_run_min_med", "delay_gain_med", "min_headway_min_p05"]
    edges = (
        edges.join(hw, on=["from_station", "to_station"], how="left")
        .with_columns(pl.col("n_headway").fill_null(0), pl.col("from_station", "to_station").cast(pl.Utf8),
                      pl.col(f64).cast(pl.Float64))
        .select(EDGE_COLS)
        .sort("n_runs", "from_station", "to_station", descending=[True, False, False])
    )

    out_deg = edges.group_by(pl.col("from_station").alias("station")).agg(pl.len().alias("out_degree"))
    in_deg = edges.group_by(pl.col("to_station").alias("station")).agg(pl.len().alias("in_degree"))
    nbrs = (
        pl.concat([
            edges.select(pl.col("from_station").alias("station"), pl.col("to_station").alias("nb")),
            edges.select(pl.col("to_station").alias("station"), pl.col("from_station").alias("nb")),
        ])
        .group_by("station").agg(pl.col("nb").n_unique().alias("n_neighbours"))
    )
    nodes = (
        sr.group_by("station").agg(
            pl.col("train_no").n_unique().alias("n_trains"),
            pl.col("dwell").filter(pl.col("dwell") >= 0).median().alias("dwell_med"),
            pl.col("rep").mean().alias("share_reported"),
        )
        .with_columns(pl.col("station").cast(pl.Utf8), pl.col("dwell_med").cast(pl.Float64))
        .join(in_deg, on="station", how="left")
        .join(out_deg, on="station", how="left")
        .join(nbrs, on="station", how="left")
        .with_columns(pl.col("in_degree", "out_degree", "n_neighbours").fill_null(0).cast(pl.UInt32))
        .with_columns((pl.col("n_neighbours") >= 3).alias("is_junction"))
        .select(NODE_COLS)
        .sort("n_trains", "station", descending=[True, False])
    )
    return nodes, edges


def _net_dir(root) -> Path:
    return Path(root).joinpath(*NETWORK_DIR)


def save_graph(nodes: pl.DataFrame, edges: pl.DataFrame, root) -> Path:
    """Write nodes/edges parquet under <root>/ref/network/. Returns the directory."""
    d = _net_dir(root)
    d.mkdir(parents=True, exist_ok=True)
    for df, name in ((nodes, NODES_FILE), (edges, EDGES_FILE)):
        tmp = d / (name + ".tmp")
        df.write_parquet(tmp)
        tmp.replace(d / name)
    return d


def load_graph(root) -> tuple[pl.DataFrame, pl.DataFrame]:
    d = _net_dir(root)
    return pl.read_parquet(d / NODES_FILE), pl.read_parquet(d / EDGES_FILE)


def corridor(edges: pl.DataFrame, stations: list[str]) -> pl.DataFrame:
    """Edges whose both endpoints are in `stations`."""
    s = list(stations)
    return edges.filter(pl.col("from_station").is_in(s) & pl.col("to_station").is_in(s))


def path(edges: pl.DataFrame, a: str, b: str, *, min_runs: int = 1) -> list[str] | None:
    """Shortest directed path a -> b by hop count (BFS). None if unreachable.

    Ties are broken towards busier edges (neighbours visited in descending n_runs).
    """
    if a == b:
        return [a]
    e = edges.filter(pl.col("n_runs") >= min_runs).sort("n_runs", descending=True)
    adj: dict[str, list[str]] = {}
    for f, t in zip(e["from_station"].to_list(), e["to_station"].to_list()):
        adj.setdefault(f, []).append(t)
    prev: dict[str, str] = {a: a}
    q = deque([a])
    while q:
        u = q.popleft()
        for v in adj.get(u, ()):
            if v in prev:
                continue
            prev[v] = u
            if v == b:
                out = [b]
                while out[-1] != a:
                    out.append(prev[out[-1]])
                return out[::-1]
            q.append(v)
    return None
