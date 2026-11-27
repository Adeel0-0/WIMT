"""C12: point-in-time corridor context features on a synthetic line A -> B -> C."""
from __future__ import annotations

import random
import statistics
from datetime import date, datetime, timedelta, timezone

import polars as pl
import pytest

from tle.features import contract as C
from tle.features.build import build_examples
from tle.features.context import add_context
from tle.ingest.base import EventBatch
from tle.lake import write_batch

SRC = "synth"
D = date(2026, 11, 10)


def ts(hh: int, mm: int, d: date = D) -> datetime:
    return datetime(d.year, d.month, d.day, hh, mm, tzinfo=timezone.utc)


class Lake:
    def __init__(self):
        self.sched, self.obs = [], []

    def run(self, train, stops, obs, d=D):
        """stops: [(station, sched_arr, sched_dep)]; obs: [(seq, event, occurred_at, delay, reported)]."""
        rid = f"{train}:{d.isoformat()}"
        for i, (stn, sa, sd) in enumerate(stops, start=1):
            self.sched.append(dict(run_id=rid, train_no=train, service_date=d, seq=i, station=stn,
                                   sched_arr=sa, sched_dep=sd, category="EXP"))
        for k, (seq, ev, occ, dl, rep) in enumerate(obs):
            self.obs.append(dict(event_id=f"{rid}|{seq}|{ev}|{k}", run_id=rid, service_date=d, seq=seq,
                                 station=stops[seq - 1][0], event=ev, occurred_at=occ,
                                 available_at=occ + timedelta(hours=12), availability="published",
                                 reported=rep, delay_min=dl))
        return rid

    def write(self, root):
        b = EventBatch(SRC)
        b.put("schedule_rev", pl.DataFrame(self.sched))
        b.put("observation", pl.DataFrame(self.obs))
        write_batch(b, root)
        return root


def abc(a_dep, b_arr, b_dep, c_arr):
    return [("A", None, a_dep), ("B", b_arr, b_dep), ("C", c_arr, None)]


@pytest.fixture
def lake(tmp_path):
    lk = Lake()
    # T1 = the example's own run
    lk.run("T1", abc(ts(10, 0), ts(10, 30), ts(10, 32), ts(11, 0)),
           [(1, "DEP", ts(10, 5), 5, True), (2, "ARR", ts(10, 40), 10, True),
            (2, "DEP", ts(10, 44), 12, True), (3, "ARR", ts(11, 0), 20, True)])
    # T2 = the train ahead; its C arrival at 10:45 is not yet usable at 10:46 (lag 2)
    lk.run("T2", abc(ts(9, 40), ts(10, 10), ts(10, 12), ts(10, 40)),
           [(1, "DEP", ts(9, 45), 5, True), (2, "ARR", ts(10, 15), 15, True),
            (2, "DEP", ts(10, 20), 18, True), (3, "ARR", ts(10, 45), 25, True)])
    # T3 = an earlier train in the same direction
    lk.run("T3", abc(ts(9, 20), ts(9, 50), ts(9, 52), ts(10, 20)),
           [(1, "DEP", ts(9, 20), 0, True), (2, "ARR", ts(9, 50), 0, True),
            (2, "DEP", ts(9, 55), 3, True), (3, "ARR", ts(10, 30), 1, True)])
    # T4 = opposite direction C -> B -> A
    lk.run("T4", [("C", None, ts(10, 15)), ("B", ts(10, 30), ts(10, 32)), ("A", ts(11, 0), None)],
           [(1, "DEP", ts(10, 20), 2, True), (2, "ARR", ts(10, 30), 4, True),
            (2, "DEP", ts(10, 35), 5, True)])
    # T5 = departs B at 10:45: usable from 10:47 only
    lk.run("T5", abc(ts(10, 10), ts(10, 40), ts(10, 42), ts(11, 10)),
           [(2, "DEP", ts(10, 45), 30, True)])
    # T6 = only an NTES-filled (unreported) observation: never evidence
    lk.run("T6", abc(ts(10, 0), ts(10, 30), ts(10, 32), ts(11, 0)),
           [(2, "ARR", ts(10, 30), 100, False), (2, "DEP", ts(10, 33), 100, False)])
    return lk.write(tmp_path / "lake")


def examples(rows):
    """rows: (run_id, issue_seq, issue_station, issue_event, issue_at, target_seq, target_station)."""
    return pl.DataFrame(rows, schema={
        "run_id": pl.Utf8, "issue_seq": pl.Int16, "issue_station": pl.Utf8, "issue_event": pl.Utf8,
        "issue_at": C.UTC_TS, "target_seq": pl.Int16, "target_station": pl.Utf8}, orient="row")


R1 = "T1:2026-11-10"
Q1 = (R1, 2, "B", "DEP", ts(10, 46), 3, "C")          # fresh DEP at B, 2 min after
Q1_LATE = (R1, 2, "B", "DEP", ts(10, 48), 3, "C")     # same event, 4 min old
Q_STALE = (R1, 2, "B", "ARR", ts(11, 10), 3, "C")     # stale: own run reached C at 11:00
Q_EMPTY = (R1, 1, "A", "DEP", ts(5, 0), 2, "B")       # before any report


def ctx(lake, rows, **kw):
    st = {}
    out = add_context(examples(rows), lake, SRC, dates=(D, D), stats=st, **kw)
    return out, st


def test_hand_computed_values(lake):
    out, st = ctx(lake, [Q1])
    r = out.row(0, named=True)
    assert r["ctx_ahead_headway_min"] == pytest.approx(26.0)       # T2 left B at 10:20
    assert r["ctx_ahead_delay"] == pytest.approx(18.0)
    assert r["ctx_ahead_trend"] == pytest.approx(3.0)              # 18 - 15 (C ARR 10:45 unusable)
    assert r["ctx_same_dir_30m"] == 1                              # T2 only (own, T5 excluded)
    assert r["ctx_opp_dir_30m"] == 1                               # T4 C -> B at 10:20
    assert r["ctx_issue_stn_delay_med_60m"] == pytest.approx(4.5)  # {0,3,4,5,15,18}
    assert r["ctx_net_delay_med_60m"] == pytest.approx(3.5)        # {0,1,2,3,4,5,15,18}
    assert r["ctx_target_arrivals_30m"] == 1                       # T3 at C 10:30
    assert r["ctx_target_stn_delay_med_60m"] == pytest.approx(1.5)  # {1 (T3 ARR), 2 (T4 DEP)}
    assert st["ctx_rows"] == 1 and "ctx_null_share" in st and st["ctx_seconds"]["total"] >= 0


def test_point_in_time_rule(lake):
    """T5's 10:45 departure and T2's 10:45 arrival become usable at 10:47, not before."""
    out, _ = ctx(lake, [Q1, Q1_LATE])
    a, b = out.row(0, named=True), out.row(1, named=True)
    assert a["ctx_ahead_headway_min"] == pytest.approx(26.0) and a["ctx_ahead_delay"] == 18
    assert b["ctx_ahead_headway_min"] == pytest.approx(3.0) and b["ctx_ahead_delay"] == 30
    assert b["ctx_ahead_trend"] is None                    # T5 has a single report
    assert a["ctx_same_dir_30m"] == 1 and b["ctx_same_dir_30m"] == 2
    assert a["ctx_target_arrivals_30m"] == 1 and b["ctx_target_arrivals_30m"] == 2
    # larger lag hides the 10:44-and-later evidence even at 10:48
    c, _ = ctx(lake, [Q1_LATE], lag=timedelta(minutes=5))
    assert c["ctx_ahead_delay"][0] == 18 and c["ctx_same_dir_30m"][0] == 1


def test_own_run_excluded(lake):
    # Fresh: own DEP at B 10:44 is usable at 10:46 but must not be "the train ahead".
    out, _ = ctx(lake, [Q1])
    assert out["ctx_ahead_headway_min"][0] != pytest.approx(2.0)
    # Stale: own run arrived at C at 11:00 (delay 20) -- the label -- before issue_at 11:10.
    out, st = ctx(lake, [Q_STALE])
    r = out.row(0, named=True)
    assert r["ctx_target_arrivals_30m"] == 1                       # T2 at 10:45 only
    assert r["ctx_target_stn_delay_med_60m"] == pytest.approx(2.0)  # {1, 2, 25}, not 20
    assert st["ctx_target_own_fixed"] == 1
    # Another run's example at the same (target_station, issue_at) keeps T1's report.
    other = ("T4:2026-11-10", 2, "B", "DEP", ts(11, 10), 3, "A")
    other_c = ("T6:2026-11-10", 2, "B", "DEP", ts(11, 10), 3, "C")
    out, _ = ctx(lake, [Q_STALE, other, other_c])
    assert out["ctx_target_arrivals_30m"].to_list() == [1, 0, 2]
    assert out["ctx_target_stn_delay_med_60m"][2] == pytest.approx(11.0)  # {1, 2, 20, 25}


def test_nulls_when_no_evidence(lake):
    out, _ = ctx(lake, [Q_EMPTY])
    r = out.row(0, named=True)
    for c in ["ctx_ahead_headway_min", "ctx_ahead_delay", "ctx_ahead_trend",
              "ctx_issue_stn_delay_med_60m", "ctx_target_stn_delay_med_60m", "ctx_net_delay_med_60m"]:
        assert r[c] is None, c
    assert r["ctx_same_dir_30m"] == 0 and r["ctx_opp_dir_30m"] == 0 and r["ctx_target_arrivals_30m"] == 0


def test_rows_order_and_dtypes_preserved(lake):
    rows = [Q_STALE, Q1, Q_EMPTY, Q1, Q1_LATE, Q_STALE, Q1]
    ex = examples(rows).with_columns(pl.int_range(pl.len()).alias("tag"))
    out = add_context(ex, lake, SRC, dates=(D, D))
    assert out.height == ex.height
    assert out["tag"].to_list() == list(range(len(rows)))
    assert out.select(ex.columns).equals(ex)
    for c, t in C.CONTEXT_FEATURES.items():
        assert out.schema[c] == t, c
    single = {q: ctx(lake, [q])[0].select(list(C.CONTEXT_FEATURES)).row(0) for q in set(rows)}
    for q, got in zip(rows, out.select(list(C.CONTEXT_FEATURES)).iter_rows()):
        assert got == single[q]


def test_build_examples_wires_context(lake):
    st = {}
    df = build_examples(lake, SRC, dates=(D, D), hist=None, context=True, stats=st)
    assert dict(df.schema) == C.EXAMPLE_SCHEMA and df.height > 0
    assert df["ctx_same_dir_30m"].null_count() < df.height
    assert st["ctx_rows"] == df.height


# ------------------------------------------------------------------ brute-force cross-check
def _brute(ev, sched_next, q, lag):
    """Naive per-row reference: ev = list of dicts (run, seq, stn, event, occ, delay)."""
    run, seq, stn, _, t, _, tstn = q
    nxt = sched_next.get((run, seq))
    use = [e for e in ev if e["occ"] + lag <= t and e["run"] != run]
    w30 = [e for e in use if e["occ"] > t - timedelta(minutes=30)]
    w60 = [e for e in use if e["occ"] > t - timedelta(minutes=60)]
    dep = lambda e, a, b: e["event"] == "DEP" and e["stn"] == a and sched_next.get((e["run"], e["seq"])) == b
    med = lambda xs: statistics.median(xs) if xs else None
    out = {}
    cand = [e for e in use if dep(e, stn, nxt)]
    a = max(cand, key=lambda e: (e["occ"], e["run"]), default=None)
    if a is not None and a["occ"] >= t - timedelta(minutes=120):
        out["ctx_ahead_headway_min"] = (t - a["occ"]).total_seconds() / 60
        out["ctx_ahead_delay"] = a["delay"]
        mine = sorted((e for e in ev if e["run"] == a["run"] and e["occ"] + lag <= t),
                      key=lambda e: (e["occ"], e["seq"], e["event"] != "ARR"))
        out["ctx_ahead_trend"] = mine[-1]["delay"] - mine[-2]["delay"] if len(mine) > 1 else None
    else:
        out.update(ctx_ahead_headway_min=None, ctx_ahead_delay=None, ctx_ahead_trend=None)
    out["ctx_same_dir_30m"] = sum(dep(e, stn, nxt) for e in w30)
    out["ctx_opp_dir_30m"] = sum(dep(e, nxt, stn) for e in w30)
    out["ctx_issue_stn_delay_med_60m"] = med([e["delay"] for e in w60 if e["stn"] == stn])
    out["ctx_target_arrivals_30m"] = sum(e["event"] == "ARR" and e["stn"] == tstn for e in w30)
    out["ctx_target_stn_delay_med_60m"] = med([e["delay"] for e in w60 if e["stn"] == tstn])
    out["ctx_net_delay_med_60m"] = med([e["delay"] for e in w60])
    return out


def test_matches_brute_force_on_random_lake(tmp_path):
    rng = random.Random(7)
    stations = ["S1", "S2", "S3", "S4", "S5"]
    lk = Lake()
    ev, sched_next, rows = [], {}, []
    for i in range(30):
        line = stations if i % 3 else stations[::-1]
        start = ts(6, 0) + timedelta(minutes=rng.randrange(0, 360))
        stops, t = [], start
        for k, s in enumerate(line):
            stops.append((s, None if k == 0 else t, None if k == len(line) - 1 else t + timedelta(minutes=2)))
            t += timedelta(minutes=rng.randrange(10, 30))
        obs, delay = [], rng.randrange(0, 20)
        for k, (s, sa, sd) in enumerate(stops, start=1):
            for evn, st_t in (("ARR", sa), ("DEP", sd)):
                if st_t is None or rng.random() < 0.15:
                    continue
                delay += rng.randrange(-2, 5)
                obs.append((k, evn, st_t + timedelta(minutes=delay), delay, rng.random() > 0.1))
        rid = lk.run(f"R{i}", stops, obs)
        for k, (s, _, _) in enumerate(stops, start=1):
            if k < len(stops):
                sched_next[(rid, k)] = stops[k][0]
        for k, evn, occ, dl, rep in obs:
            if rep:
                ev.append(dict(run=rid, seq=k, stn=stops[k - 1][0], event=evn, occ=occ, delay=dl))
        for k, evn, occ, dl, rep in obs:
            if rep and k < len(stops) and rng.random() < 0.5:
                age = timedelta(minutes=rng.choice([2, 2, 7, 33]))
                for tk in range(k + 1, len(stops) + 1):
                    rows.append((rid, k, stops[k - 1][0], evn, occ + age, tk, stops[tk - 1][0]))
    root = lk.write(tmp_path / "lake")
    rng.shuffle(rows)
    out = add_context(examples(rows), root, SRC, dates=(D, D))
    assert out.height == len(rows)
    for q, got in zip(rows, out.select(list(C.CONTEXT_FEATURES)).iter_rows(named=True)):
        want = _brute(ev, sched_next, q, C.LAG)
        for c in C.CONTEXT_FEATURES:
            if want[c] is None:
                assert got[c] is None, (c, q, got[c])
            else:
                assert got[c] == pytest.approx(want[c], abs=1e-4), (c, q, got[c], want[c])
