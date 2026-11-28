"""Hypothetical-hold demo on a real snapshot (Phase 3, C11 recipe).

    uv run python jobs/hold_demo.py --at 2026-11-20T15:30:00Z --hold-run 12704 --station BZA --minutes 15

Everything printed is labelled HYPOTHETICAL: it shows how the transparent event-graph model
says a delay *would* spread under its minimum-run / dwell / headway rules. It is not a dispatch
decision and not a forecast.
"""
from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path

import polars as pl

from tle.network.graph import load_graph
from tle.network.propagate import hold_scenario, propagate, snapshot_from_lake

BZA_CORRIDOR = ["NDD", "TDD", "EE", "BZA", "TEL", "BPP", "CLX", "OGL"]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--lake", default="data/lake")
    p.add_argument("--source", default="pjay_live")
    p.add_argument("--at", default="2026-11-20T15:30:00+00:00")
    p.add_argument("--stations", nargs="+", default=BZA_CORRIDOR)
    p.add_argument("--hold-run", default="12704", help="train number or run_id to hold")
    p.add_argument("--station", default="BZA")
    p.add_argument("--minutes", type=float, default=15)
    a = p.parse_args(argv)

    lake = Path(a.lake)
    at = datetime.fromisoformat(a.at.replace("Z", "+00:00"))
    graph = load_graph(lake)
    snap = snapshot_from_lake(lake, a.source, at, a.stations)
    base = propagate(snap, graph)
    run_ids = base["run_id"].unique().to_list()
    hold = a.hold_run if ":" in a.hold_run else next(
        (r for r in run_ids if r.startswith(f"{int(a.hold_run):05d}:") or r.startswith(f"{a.hold_run}:")), None)
    if hold is None:
        raise SystemExit(f"train {a.hold_run} is not active on {a.stations} at {at}")
    print(f"snapshot {at:%Y-%m-%d %H:%M} UTC: {len(run_ids)} active runs, {base.height} events")
    print("binding constraints:", dict(base["binding_constraint"].value_counts().iter_rows()))
    sc = hold_scenario(snap, graph, hold, a.station, a.minutes)
    changed = sc.filter(pl.col("delta_min").abs() > 0.5).sort("run_id", "seq", "event")
    with pl.Config(tbl_rows=60, tbl_width_chars=160):
        print(f"\nHYPOTHETICAL: hold {hold} at {a.station} for {a.minutes:g} min -> "
              f"{changed.height} events in {changed['run_id'].n_unique()} runs change")
        print(changed.select("run_id", "station", "event", "eta_base", "eta", "delta_min",
                             "binding_constraint", "binding_run_id"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
