from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import polars as pl
import pytest

from tle.core.schema import UTC_TS
from tle.ingest.base import EventBatch
from tle.lake import write_batch
from tle.network import (
    Snapshot, build_segment_graph, corridor, hold_scenario, load_graph, path, propagate,
    save_graph, snapshot_from_lake,
)

SRC = "net_test"
D1 = date(2026, 11, 20)


def T(h: int, m: int = 0) -> datetime:
    return datetime(2026, 11, 20, h, m, tzinfo=timezone.utc)


# ---------------------------------------------------------------- hand-made lake
#   r1 (T1): A 10:00 -> B 10:30/10:32 -> C 11:00   reported throughout
#   r2 (T2): A 10:10 -> B 10:40                    reported
#   r3 (T3): D 09:00 -> B 09:20                    no reports
SCHED = [
    ("r1", "T1", 1, "A", None, T(10, 0)), ("r1", "T1", 2, "B", T(10, 30), T(10, 32)),
    ("r1", "T1", 3, "C", T(11, 0), None),
    ("r2", "T2", 1, "A", None, T(10, 10)), ("r2", "T2", 2, "B", T(10, 40), None),
    ("r3", "T3", 1, "D", None, T(9, 0)), ("r3", "T3", 2, "B", T(9, 20), None),
]
OBS = [  # run, seq, station, event, occurred_at, delay
    ("r1", 1, "A", "DEP", T(10, 5), 5), ("r1", 2, "B", "ARR", T(10, 33), 3),
    ("r1", 2, "B", "DEP", T(10, 35), 3), ("r1", 3, "C", "ARR", T(11, 10), 10),
    ("r2", 1, "A", "DEP", T(10, 20), 10), ("r2", 2, "B", "ARR", T(10, 45), 5),
]


@pytest.fixture()
def lake(tmp_path):
    b = EventBatch(SRC)
    b.put("schedule_rev", pl.DataFrame({
        "run_id": [r[0] for r in SCHED], "train_no": [r[1] for r in SCHED],
        "service_date": [D1] * len(SCHED), "seq": [r[2] for r in SCHED],
        "station": [r[3] for r in SCHED],
        "sched_arr": pl.Series([r[4] for r in SCHED], dtype=UTC_TS),
        "sched_dep": pl.Series([r[5] for r in SCHED], dtype=UTC_TS),
    }))
    b.put("observation", pl.DataFrame({
        "event_id": [f"{o[0]}|{o[1]}|{o[3]}" for o in OBS], "run_id": [o[0] for o in OBS],
        "service_date": [D1] * len(OBS), "seq": [o[1] for o in OBS],
        "station": [o[2] for o in OBS], "event": [o[3] for o in OBS],
        "occurred_at": pl.Series([o[4] for o in OBS], dtype=UTC_TS),
        "delay_min": [o[5] for o in OBS], "reported": [True] * len(OBS),
    }))
    write_batch(b, tmp_path)
    return tmp_path


def _edge(edges, a, b):
    rows = edges.filter((pl.col("from_station") == a) & (pl.col("to_station") == b)).to_dicts()
    assert len(rows) == 1
    return rows[0]


def test_edge_aggregation(lake):
    nodes, edges = build_segment_graph(lake, SRC)
    assert edges.height == 3
    ab = _edge(edges, "A", "B")
    assert ab["n_runs"] == 2 and ab["n_trains"] == 2
    assert ab["sched_run_min_med"] == pytest.approx(30.0)
    assert ab["act_run_min_med"] == pytest.approx(26.5)          # runs of 28 and 25 min
    assert ab["act_run_min_p10"] == pytest.approx(25.3)          # linear interpolation
    assert ab["delay_gain_med"] == pytest.approx(-3.5)           # (3-5), (5-10)
    assert ab["min_headway_min_p05"] == pytest.approx(15.0)      # deps 10:05, 10:20
    bc = _edge(edges, "B", "C")
    assert bc["sched_run_min_med"] == pytest.approx(28.0)
    assert bc["act_run_min_med"] == pytest.approx(35.0) and bc["delay_gain_med"] == pytest.approx(7.0)
    assert bc["min_headway_min_p05"] is None
    db = _edge(edges, "D", "B")
    assert db["n_runs"] == 1 and db["act_run_min_med"] is None


def test_nodes_and_junction(lake, tmp_path):
    nodes, edges = build_segment_graph(lake, SRC)
    n = {r["station"]: r for r in nodes.to_dicts()}
    assert n["B"]["is_junction"] and n["B"]["n_neighbours"] == 3
    assert n["B"]["in_degree"] == 2 and n["B"]["out_degree"] == 1
    assert not n["A"]["is_junction"]
    assert n["B"]["n_trains"] == 3 and n["B"]["dwell_med"] == pytest.approx(2.0)
    assert n["A"]["share_reported"] == pytest.approx(1.0)
    assert n["D"]["share_reported"] == pytest.approx(0.0)
    save_graph(nodes, edges, tmp_path)
    n2, e2 = load_graph(tmp_path)
    assert n2.equals(nodes) and e2.equals(edges)
    assert corridor(edges, ["A", "B"]).height == 1
    assert path(edges, "D", "C") == ["D", "B", "C"]
    assert path(edges, "C", "A") is None


# ---------------------------------------------------------------- propagation
def _edges(rows):
    return pl.DataFrame(rows, schema={"from_station": pl.Utf8, "to_station": pl.Utf8,
                                      "act_run_min_p10": pl.Float64,
                                      "min_headway_min_p05": pl.Float64}, orient="row")


def _snap(at, stops, pos):
    st = pl.DataFrame(stops, schema={"run_id": pl.Utf8, "train_no": pl.Utf8, "seq": pl.Int16,
                                     "station": pl.Utf8, "sched_arr": UTC_TS, "sched_dep": UTC_TS},
                      orient="row")
    ps = pl.DataFrame(pos, schema={"run_id": pl.Utf8, "last_seq": pl.Int16, "last_station": pl.Utf8,
                                   "last_event": pl.Utf8, "last_time": UTC_TS,
                                   "last_delay_min": pl.Int32}, orient="row")
    return Snapshot(at=at, stops=st, position=ps)


def _row(df, run, station, event):
    r = df.filter((pl.col("run_id") == run) & (pl.col("station") == station) & (pl.col("event") == event))
    assert r.height == 1
    return r.to_dicts()[0]


LONE_STOPS = [("X", "1", 2, "B", T(10, 30), T(10, 32)), ("X", "1", 3, "C", T(11, 0), None)]
GRAPH = _edges([("A", "B", 20.0, 3.0), ("B", "C", 20.0, 3.0), ("D", "E", 20.0, 3.0)])


def test_lone_train_follows_schedule():
    snap = _snap(T(10, 0), LONE_STOPS, [("X", 1, "A", "DEP", T(10, 0), 0)])
    out, info = propagate(snap, GRAPH, return_info=True)
    assert out.height == 3 and info["converged"]
    assert set(out["binding_constraint"]) == {"schedule"}
    assert out["eta"].to_list() == out["sched_time"].to_list()


def test_lone_late_train_uses_min_run_and_dwell():
    snap = _snap(T(10, 20), LONE_STOPS, [("X", 1, "A", "DEP", T(10, 20), 20)])
    out = propagate(snap, GRAPH)
    arr_b, dep_b, arr_c = _row(out, "X", "B", "ARR"), _row(out, "X", "B", "DEP"), _row(out, "X", "C", "ARR")
    assert arr_b["eta"] == T(10, 40) and arr_b["binding_constraint"] == "own_run"
    assert dep_b["eta"] == T(10, 41) and dep_b["binding_constraint"] == "own_dwell"
    assert arr_c["eta"] == T(11, 1) and arr_c["binding_constraint"] == "own_run"
    # Missing edge -> 0.9 x this run's scheduled run time (B->C sched 28 min -> 25.2).
    out2 = propagate(snap, _edges([("A", "B", 20.0, 3.0)]))
    assert _row(out2, "X", "C", "ARR")["eta"] == T(10, 41) + timedelta(minutes=25.2)


def _two_trains():
    stops = [
        ("L", "1", 2, "B", T(10, 0), T(10, 2)), ("L", "1", 3, "C", T(10, 30), None),
        ("F", "2", 5, "B", T(10, 10), T(10, 22)), ("F", "2", 6, "C", T(10, 50), None),
        ("U", "3", 1, "D", None, T(10, 30)), ("U", "3", 2, "E", T(11, 0), None),
    ]
    pos = [("L", 2, "B", "ARR", T(10, 20), 20), ("F", 5, "B", "ARR", T(10, 12), 2),
           ("U", 0, "Z", "ARR", T(10, 0), 0)]
    return _snap(T(10, 20), stops, pos)


def test_follower_pushed_by_headway():
    out, info = propagate(_two_trains(), GRAPH, return_info=True)
    assert info["converged"] and info["n_iter"] <= 5
    lead = _row(out, "L", "B", "DEP")
    assert lead["eta"] == T(10, 21) and lead["binding_constraint"] == "own_dwell"
    fol = _row(out, "F", "B", "DEP")
    assert fol["eta"] == T(10, 24)                       # 10:21 + 3 min headway (> sched 10:22)
    assert fol["binding_constraint"] == "headway" and fol["binding_run_id"] == "L"
    assert _row(out, "U", "D", "DEP")["binding_constraint"] == "schedule"


def test_hold_scenario_deltas():
    h = hold_scenario(_two_trains(), GRAPH, "L", "B", 15)
    assert h["hypothetical"].all()
    d = {(r["run_id"], r["station"], r["event"]): r["delta_min"] for r in h.to_dicts()}
    assert d[("L", "B", "DEP")] == pytest.approx(15.0)
    assert d[("L", "C", "ARR")] == pytest.approx(15.0)
    assert d[("F", "B", "DEP")] == pytest.approx(15.0)   # 10:36 + 3 = 10:39 vs 10:24
    assert d[("F", "C", "ARR")] > 0
    assert d[("U", "D", "DEP")] == 0 and d[("U", "E", "ARR")] == 0
    assert _row(h, "L", "B", "DEP")["binding_constraint"] == "hold"
    with pytest.raises(ValueError):
        hold_scenario(_two_trains(), GRAPH, "L", "Q", 15)


def test_fixed_point_terminates_on_chain():
    # 30 runs queued on one edge, all late: chain of headway pushes, must converge.
    stops, pos = [], []
    for i in range(30):
        r = f"R{i:02d}"
        stops += [(r, r, 1, "A", None, T(10, 0) + timedelta(minutes=i)), (r, r, 2, "B", T(11, 0), None)]
        pos.append((r, 0, "Y", "ARR", T(9, 0), 0))
    out, info = propagate(_snap(T(10, 0), stops, pos), GRAPH, return_info=True)
    assert info["converged"]
    deps = out.filter(pl.col("event") == "DEP").sort("eta")["eta"].to_list()
    gaps = [(b - a).total_seconds() / 60 for a, b in zip(deps, deps[1:])]
    assert min(gaps) >= 3.0 - 1e-6


def test_snapshot_from_lake(lake):
    snap = snapshot_from_lake(lake, SRC, T(10, 25), ["A", "B", "C"])
    pos = {r["run_id"]: r for r in snap.position.to_dicts()}
    assert set(pos) == {"r1", "r2"}                      # r3 has no reports
    assert pos["r1"]["last_event"] == "DEP" and pos["r1"]["last_station"] == "A"
    assert pos["r2"]["last_time"] == T(10, 20)
    assert snap.stops.filter(pl.col("run_id") == "r1")["station"].to_list() == ["B", "C"]
    # Lag rule: r2's 10:20 departure is not usable at 10:21 (needs occurred_at + 2 <= at).
    snap2 = snapshot_from_lake(lake, SRC, T(10, 21), ["A", "B", "C"])
    assert set(snap2.position["run_id"]) == {"r1"}
    _, edges = build_segment_graph(lake, SRC)
    out = propagate(snap, edges)
    assert out.height == snap.stops.height + 1          # r1: B ARR, B DEP, C ARR; r2: B ARR


def test_queue_order_follows_readiness():
    # L is pushed upstream (headway behind M on A->B), so at B the on-time F is ready first
    # and must not be queued behind L just because L looked earlier on own state alone.
    stops = [
        ("M", "1", 1, "A", None, T(9, 59)), ("M", "1", 2, "B", T(10, 30), None),
        ("L", "2", 1, "A", None, T(10, 0)), ("L", "2", 2, "B", T(10, 10), T(10, 12)),
        ("L", "2", 3, "C", T(11, 0), None),
        ("F", "3", 4, "B", T(10, 0), T(10, 22)), ("F", "3", 5, "C", T(11, 0), None),
    ]
    pos = [("M", 0, "Y", "ARR", T(9, 50), 0), ("L", 0, "Y", "ARR", T(9, 55), 0),
           ("F", 4, "B", "ARR", T(9, 55), 0)]
    out, info = propagate(_snap(T(9, 58), stops, pos), GRAPH, return_info=True)
    assert info["converged"]
    assert _row(out, "L", "A", "DEP")["binding_constraint"] == "headway"
    f = _row(out, "F", "B", "DEP")
    assert f["eta"] == T(10, 22) and f["binding_constraint"] == "schedule"
    l_ = _row(out, "L", "B", "DEP")
    assert l_["eta"] == T(10, 25) and l_["binding_constraint"] == "headway" and l_["binding_run_id"] == "F"
