"""C6: point-in-time example builder + hist priors on a tiny synthetic lake."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import polars as pl
import pytest

from tle.features import contract as C
from tle.features.build import (
    assign_split, build_all, build_examples, load_examples, sample_run_ids, trim_dates,
    write_examples,
)
from tle.features.hist import Hist, fit_hist
from tle.ingest.base import EventBatch
from tle.lake import scan, write_batch

SRC = "synth"
D1 = date(2026, 10, 10)   # "train" date
D2 = date(2026, 10, 11)   # "test" date
LAG = C.LAG


def ts(d: date, hh: int, mm: int) -> datetime:
    return datetime(d.year, d.month, d.day, hh, mm, tzinfo=timezone.utc) + timedelta(minutes=0)


class LakeBuilder:
    def __init__(self):
        self.sched, self.obs, self.act, self.exc = [], [], [], []

    def run(self, train, d, stops, obs=(), acts=None, category="EXP"):
        """stops: list of (station, sched_arr, sched_dep) as datetimes or None.
        obs: (seq, event, occurred_at, delay, reported). acts: {seq: (act_arr, delay, eligible)}."""
        rid = f"{train}:{d.isoformat()}"
        for i, (stn, sa, sd) in enumerate(stops, start=1):
            self.sched.append(dict(run_id=rid, train_no=train, service_date=d, seq=i, station=stn,
                                   sched_arr=sa, sched_dep=sd, category=category))
        for k, (seq, ev, occ, dl, rep) in enumerate(obs):
            self.obs.append(dict(event_id=f"{rid}|{seq}|{ev}|{k}", run_id=rid, service_date=d, seq=seq,
                                 station=stops[seq - 1][0], event=ev, occurred_at=occ,
                                 available_at=occ + timedelta(hours=12), availability="published",
                                 reported=rep, delay_min=dl))
        for seq, (aa, dl, el) in (acts or {}).items():
            self.act.append(dict(run_id=rid, service_date=d, seq=seq, station=stops[seq - 1][0],
                                 act_arr=aa, arr_delay_min=dl, arr_reported=True, label_eligible=el))
        return rid

    def exception(self, rid, d, kind="cancelled"):
        self.exc.append(dict(run_id=rid, service_date=d, kind=kind))

    def write(self, root):
        b = EventBatch(SRC)
        b.put("schedule_rev", pl.DataFrame(self.sched))
        if self.obs:
            b.put("observation", pl.DataFrame(self.obs))
        if self.act:
            b.put("actual", pl.DataFrame(self.act))
        if self.exc:
            b.put("exception", pl.DataFrame(self.exc))
        write_batch(b, root)
        return root


def run_a(lb: LakeBuilder, d=D1, train="100", s3_delay=15):
    """4 stops; S3 ARR is NOT reported (NTES-filled, delay 99)."""
    stops = [("S1", None, ts(d, 10, 0)), ("S2", ts(d, 10, 30), ts(d, 10, 32)),
             ("S3", ts(d, 11, 0), ts(d, 11, 2)), ("S4", ts(d, 11, 30), None)]
    obs = [(1, "DEP", ts(d, 10, 5), 5, True),
           (2, "ARR", ts(d, 10, 40), 10, True),
           (2, "DEP", ts(d, 10, 44), 12, True),
           (3, "ARR", ts(d, 11, 0) + timedelta(minutes=s3_delay), 99, False),
           (3, "DEP", ts(d, 11, 17), 15, True),
           (4, "ARR", ts(d, 11, 50), 20, True)]
    acts = {2: (ts(d, 10, 40), 10, True),
            3: (ts(d, 11, 0) + timedelta(minutes=s3_delay), s3_delay, True),
            4: (ts(d, 11, 50), 20, True)}
    return lb.run(train, d, stops, obs, acts)


def run_b(lb: LakeBuilder, d=D1):
    """Late-reported glitch: the seq-2 ARR has occurred_at AFTER the seq-3 arrival."""
    stops = [("P1", None, ts(d, 8, 0)), ("P2", ts(d, 8, 30), ts(d, 8, 31)),
             ("P3", ts(d, 9, 0), ts(d, 9, 1)), ("P4", ts(d, 9, 30), None)]
    obs = [(1, "DEP", ts(d, 8, 0), 0, True),
           (3, "ARR", ts(d, 9, 5), 5, True),
           (2, "ARR", ts(d, 9, 20), 50, True),      # late / out-of-order
           (4, "ARR", ts(d, 9, 40), 10, True)]
    acts = {2: (ts(d, 8, 35), 5, True), 3: (ts(d, 9, 5), 5, True), 4: (ts(d, 9, 40), 10, True)}
    return lb.run("200", d, stops, obs, acts)


def run_c(lb: LakeBuilder, d=D1):
    """16 stops 10 min apart, then a far terminus 300 min later (filters)."""
    stops = [(f"C{i}", None if i == 1 else ts(d, 2, 0) + timedelta(minutes=10 * (i - 1)),
              ts(d, 2, 0) + timedelta(minutes=10 * (i - 1))) for i in range(1, 17)]
    stops.append(("CFAR", stops[-1][2] + timedelta(minutes=300), None))
    obs = [(i, "DEP", stops[i - 1][2] + timedelta(minutes=1), 1, True) for i in range(1, 17)]
    acts = {i: (stops[i - 1][1] + timedelta(minutes=1), 1, True) for i in range(2, 18)}
    return lb.run("300", d, stops, obs, acts)


@pytest.fixture
def lake(tmp_path):
    lb = LakeBuilder()
    run_a(lb)
    run_b(lb)
    run_c(lb)
    rid_e = run_a(lb, train="400")
    lb.exception(rid_e, D1, "partially_cancelled")
    run_a(lb, d=D2, s3_delay=500)                # extreme delay on a TEST date
    return lb.write(tmp_path / "lake")


def build(lake, dates=(D1, D2), **kw):
    st = {}
    df = build_examples(lake, SRC, dates=dates, hist=kw.pop("hist", None), stats=st, **kw)
    return df, st


# --------------------------------------------------------------------------------- tests
def test_schema_conforms(lake):
    df, _ = build(lake)
    assert df.height > 0
    assert dict(df.schema) == C.EXAMPLE_SCHEMA
    assert set(df["split"].unique()) == {"unassigned"}


def test_point_in_time_rule(lake):
    """Recompute every evidence feature from only obs with occurred_at + lag <= issue_at."""
    df, _ = build(lake)
    obs = scan(lake, "observation", sources=[SRC]).filter(pl.col("reported")).collect()
    obs = obs.with_columns(pl.col("event").replace_strict({"ARR": 0, "DEP": 1}).alias("rk")) \
             .sort("run_id", "occurred_at", "seq", "rk")
    for row in df.unique(["run_id", "issue_seq", "issue_event"]).iter_rows(named=True):
        known = obs.filter((pl.col("run_id") == row["run_id"])
                           & (pl.col("occurred_at") + LAG <= row["issue_at"]))
        assert known.height >= 1
        # the issuing event itself is the latest available one
        assert known["delay_min"][-1] == row["d_last"]
        assert known["event"][-1] == row["issue_event"]
        assert known["seq"][-1] == row["issue_seq"]
        assert row["n_reported_so_far"] == known.height
        if known.height > 1:
            assert known["delay_min"][-2] == row["d_prev"]
        else:
            assert row["d_prev"] is None
        # no future observation leaked: issue_at is exactly occurred_at + lag of a known obs
        assert known["occurred_at"][-1] + LAG == row["issue_at"]


def test_reported_only_and_trend_dwell(lake):
    df, _ = build(lake, dates=[D1])
    a = df.filter(pl.col("train_no") == "100")
    # S3 ARR was not reported -> never an issue event, its delay 99 never used
    assert a.filter((pl.col("issue_seq") == 3) & (pl.col("issue_event") == "ARR")).height == 0
    assert 99 not in a["d_last"].to_list() and 99 not in a["d_prev"].drop_nulls().to_list()
    s2dep = a.filter((pl.col("issue_seq") == 2) & (pl.col("issue_event") == "DEP")).row(0, named=True)
    assert (s2dep["d_last"], s2dep["d_prev"], s2dep["d_trend"]) == (12, 10, 2)
    assert s2dep["dwell_over_min"] == pytest.approx((44 - 40) - 2)
    assert s2dep["n_reported_so_far"] == 3
    s3dep = a.filter((pl.col("issue_seq") == 3) & (pl.col("issue_event") == "DEP")).row(0, named=True)
    assert s3dep["d_prev"] == 12 and s3dep["n_reported_so_far"] == 4
    assert s3dep["dwell_over_min"] is None            # ARR not reported
    # issue at last stop excluded
    assert a["issue_seq"].max() < 4
    # horizon / labels at S2 DEP -> S4
    t = a.filter((pl.col("issue_seq") == 2) & (pl.col("issue_event") == "DEP") & (pl.col("target_seq") == 4)).row(0, named=True)
    # sched S4 11:30 + 12 min - issue_at (10:44 + 2) = 34 + ... -> 11:42 - 10:46 = 56
    assert t["horizon_min"] == pytest.approx(56)
    assert t["sched_gap_min"] == pytest.approx(58)
    assert t["y_arr_delay"] == 20 and t["r"] == 8 and t["label_eligible"] is True
    assert t["stops_ahead"] == 2 and t["stops_total"] == 4
    assert t["progress"] == pytest.approx(0.5)
    assert t["hour_ist"] == 16 and t["weekday"] == D1.weekday() and t["target_day_offset"] == 0
    assert t["category"] == "EXP"


def test_horizon_and_stops_filters(lake):
    df, _ = build(lake, dates=[D1])
    c = df.filter(pl.col("train_no") == "300")
    assert c.height > 0
    assert c["stops_ahead"].max() == C.MAX_STOPS_AHEAD
    assert c["sched_gap_min"].max() <= C.MAX_HORIZON_MIN
    assert "CFAR" not in c["target_station"].to_list()
    assert (df["target_seq"] > df["issue_seq"]).all()


def test_exception_runs_excluded(lake):
    df, st = build(lake)
    assert "400" not in df["train_no"].to_list()
    assert st["runs_exception_excluded"] == 1


def test_leakage_dropped(lake):
    df, st = build(lake, dates=[D1])
    b = df.filter(pl.col("train_no") == "200")
    # issue at P2 ARR (occurred 9:20) -> target P3 actually arrived 9:05: dropped
    assert b.filter((pl.col("issue_seq") == 2) & (pl.col("target_seq") == 3)).height == 0
    assert st["leak_dropped"] >= 1
    # PIT ordering: issue at P2 ARR has d_prev from P3 ARR (5), not from seq order
    p2 = b.filter(pl.col("issue_seq") == 2).row(0, named=True)
    assert p2["d_prev"] == 5 and p2["n_reported_so_far"] == 3
    # and the P3 ARR issue does not see the late P2 report
    p3 = b.filter(pl.col("issue_seq") == 3).row(0, named=True)
    assert p3["d_prev"] == 0 and p3["n_reported_so_far"] == 2


def test_hist_uses_train_dates_only(lake, tmp_path):
    h = fit_hist(lake, SRC, [D1])
    r = h.ts_arr.filter((pl.col("train_no") == "100") & (pl.col("station") == "S3")).row(0, named=True)
    assert r["hist_target_delay_med"] == 15 and r["hist_n"] == 1   # D2's 500 ignored
    assert h.st_arr.filter(pl.col("station") == "S3")["hist_station_delay_med"].item() == 15  # 400 excluded (exception)
    both = fit_hist(lake, SRC, (D1, D2))
    assert both.ts_arr.filter((pl.col("train_no") == "100") & (pl.col("station") == "S3"))["hist_target_delay_med"].item() == pytest.approx(257.5)
    # issue prior falls back to departure delay at the origin (no arrival there)
    assert h.ts_any.filter((pl.col("train_no") == "100") & (pl.col("station") == "S1")).height == 0  # no actual row for S1
    # join + save/load
    h.save(tmp_path / "h")
    h2 = Hist.load(tmp_path / "h")
    df, _ = build(lake, dates=[D2], hist=h2)
    t = df.filter((pl.col("issue_station") == "S2") & (pl.col("issue_event") == "DEP") & (pl.col("target_station") == "S3")).row(0, named=True)
    assert t["hist_target_delay_med"] == 15 and t["hist_issue_delay_med"] == 10
    assert t["hist_delta_med"] == 5 and t["hist_n"] == 1
    assert dict(df.schema) == C.EXAMPLE_SCHEMA


def test_sampling_deterministic(lake):
    ids = [f"{i}:2026-10-10" for i in range(2000)]
    s1, s2 = sample_run_ids(ids, 0.3, seed=0), sample_run_ids(ids, 0.3, seed=0)
    assert s1 == s2 and 450 < len(s1) < 750
    assert sample_run_ids(ids, 0.3, seed=1) != s1
    assert set(sample_run_ids(ids, 0.1)) <= set(s1)     # nested fractions
    a, _ = build(lake, sample_runs_frac=0.5)
    b, _ = build(lake, sample_runs_frac=0.5)
    assert a.equals(b)


def test_split_write_load_and_build_all(tmp_path):
    lb = LakeBuilder()
    start = date(2026, 10, 1)
    for k in range(20):
        d = start + timedelta(days=k)
        n = 1 if k == 0 else 4                     # leading thin day gets trimmed
        for j in range(n):
            run_a(lb, d=d, train=f"{500 + j}")
    root = lb.write(tmp_path / "lake")
    assert trim_dates(root, SRC) == (start + timedelta(days=1), start + timedelta(days=19))
    stats = build_all(root, SRC, version="t", chunk_days=3, log=None)
    lf = load_examples(root, "t")
    df = lf.collect()
    assert dict(df.schema) == C.EXAMPLE_SCHEMA
    assert sum(stats["rows_per_split"].values()) == df.height
    assert set(df["split"].unique()) <= {"train", "calib", "test", "gap"}
    assert {"train", "calib", "test"} <= set(df["split"].unique())
    tr = stats["split"]["train"]
    assert df.filter(pl.col("split") == "train")["service_date"].max() <= tr[1]
    assert load_examples(root, "t", splits=["test"]).collect()["split"].unique().to_list() == ["test"]
    assert (root / "features" / "v=t" / "_hist" / "ts_arr.parquet").exists()
    # assign_split on explicit ranges + roundtrip
    x = assign_split(df, {"train": (start, start), "test": (start + timedelta(days=5), start + timedelta(days=13))})
    assert set(x["split"].unique()) == {"gap", "test"}
    write_examples(x, tmp_path / "o", "z")
    assert load_examples(tmp_path / "o", "z").collect().height == x.height


# ----------------------------------------------------------------------- v2: evidence age
def test_v1_default_age_is_lag_and_fresh(lake):
    df, _ = build(lake)
    assert (df["evidence_age_min"] == LAG.total_seconds() / 60).all()
    assert set(df["freshness"].unique()) == {"FRESH"}


def test_v2_sampled_age_matches_issue_time_and_is_deterministic(lake):
    df, _ = build(lake, age_max_min=60.0, fresh_share=0.3, seed=7)
    df2, _ = build(lake, age_max_min=60.0, fresh_share=0.3, seed=7)
    assert df.equals(df2)
    ages = df.unique(["run_id", "issue_seq", "issue_event"])["evidence_age_min"]
    assert ages.n_unique() > 3 and ages.min() >= 0 and ages.max() <= 60
    # issue_at - evidence time == age, and evidence is still the issuing event itself
    obs = scan(lake, "observation", sources=[SRC]).filter(pl.col("reported")).collect()
    j = df.join(obs.select("run_id", pl.col("seq").alias("issue_seq"),
                           pl.col("event").alias("issue_event"), "occurred_at", "delay_min"),
                on=["run_id", "issue_seq", "issue_event"])
    gap = (j["issue_at"] - j["occurred_at"]).dt.total_milliseconds() / 60000
    assert ((gap - j["evidence_age_min"]).abs() < 0.01).all()
    assert (j["d_last"] == j["delay_min"].cast(pl.Float32)).all()


def test_v2_freshness_tiers():
    df = pl.DataFrame({"evidence_age_min": [0.0, 15.0, 15.1, 45.0, 50.0]})
    assert df.select(C.freshness_expr())["freshness"].to_list() == ["FRESH", "FRESH", "AGING", "AGING", "STALE"]


def test_v2_keeps_targets_passed_during_gap(lake):
    # Run A: S2 DEP at 10:44 (+12). Target S3 actually arrived 11:15. With a 60-min-old
    # issue (11:44) the train has already passed S3, but nobody knew: keep the row.
    df, st = build(lake, dates=[D1], lag=timedelta(minutes=60))
    a = df.filter((pl.col("train_no") == "100") & (pl.col("issue_seq") == 2)
                  & (pl.col("issue_event") == "DEP") & (pl.col("target_seq") == 3))
    assert a.height == 1
    row = a.row(0, named=True)
    assert row["evidence_age_min"] == 60 and row["freshness"] == "STALE"
    reached_at = row["sched_target_arr"] + timedelta(minutes=row["y_arr_delay"])
    assert reached_at < row["issue_at"]              # already passed, still a training row
    # Real data errors (target arrived before the evidence event) are still dropped.
    b = df.filter((pl.col("train_no") == "200") & (pl.col("issue_seq") == 2) & (pl.col("target_seq") == 3))
    assert b.height == 0
