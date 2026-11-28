from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import polars as pl

from tle.core.schema import conform
from tle.ingest.base import EventBatch
from tle.ingest.validate import ValidationResult, validate

D = date(2026, 11, 24)
T0 = datetime(2026, 11, 24, 0, 0, tzinfo=timezone.utc)
RUN = "12728:2026-11-24"


def t(minutes: int | None) -> datetime | None:
    return None if minutes is None else T0 + timedelta(minutes=minutes)


def sched(rows: list[tuple], run: str = RUN) -> pl.DataFrame:
    """rows: (seq, station, arr_min, dep_min)"""
    return conform(pl.DataFrame({
        "run_id": [run] * len(rows), "train_no": [run.split(":")[0]] * len(rows),
        "service_date": [D] * len(rows), "seq": [r[0] for r in rows], "station": [r[1] for r in rows],
        "sched_arr": [t(r[2]) for r in rows], "sched_dep": [t(r[3]) for r in rows],
    }, schema_overrides={"sched_arr": pl.Datetime("ms", "UTC"), "sched_dep": pl.Datetime("ms", "UTC")}),
        "schedule_rev")


def obs(rows: list[tuple], run: str = RUN) -> pl.DataFrame:
    """rows: (event_id, seq, event, occurred_min, delay_min)"""
    return conform(pl.DataFrame({
        "event_id": [r[0] for r in rows], "run_id": [run] * len(rows), "service_date": [D] * len(rows),
        "seq": [r[1] for r in rows], "station": ["X"] * len(rows), "event": [r[2] for r in rows],
        "occurred_at": [t(r[3]) for r in rows], "delay_min": [r[4] for r in rows],
    }, schema_overrides={"occurred_at": pl.Datetime("ms", "UTC"), "delay_min": pl.Int32}), "observation")


def actual(rows: list[tuple], run: str = RUN) -> pl.DataFrame:
    """rows: (seq, act_arr_min, arr_delay, dep_delay)"""
    return conform(pl.DataFrame({
        "run_id": [run] * len(rows), "service_date": [D] * len(rows), "seq": [r[0] for r in rows],
        "act_arr": [t(r[1]) for r in rows], "arr_delay_min": [r[2] for r in rows],
        "dep_delay_min": [r[3] for r in rows],
    }, schema_overrides={"act_arr": pl.Datetime("ms", "UTC"), "arr_delay_min": pl.Int32,
                         "dep_delay_min": pl.Int32}), "actual")


def exc(rows: list[tuple]) -> pl.DataFrame:
    """rows: (run_id, kind)"""
    return conform(pl.DataFrame({
        "run_id": [r[0] for r in rows], "service_date": [D] * len(rows), "kind": [r[1] for r in rows],
    }, schema={"run_id": pl.Utf8, "service_date": pl.Date, "kind": pl.Utf8}), "exception")


GOOD_SCHED = [(1, "A", None, 0), (2, "B", 60, 65), (3, "C", 120, None)]
GOOD_OBS = [("e1", 1, "DEP", 5, 5), ("e2", 2, "ARR", 70, 10), ("e3", 2, "DEP", 75, 10), ("e4", 3, "ARR", 130, 10)]


def batch(**frames) -> EventBatch:
    b = EventBatch(source="test")
    for k, v in frames.items():
        b.put(k, v)
    return b


def good_batch() -> EventBatch:
    return batch(schedule_rev=sched(GOOD_SCHED), observation=obs(GOOD_OBS),
                 actual=actual([(2, 70, 10, 10), (3, 130, 10, None)]))


def reasons(r: ValidationResult, table: str) -> list[str]:
    return r.quarantine[table].sort("_reason")["_reason"].to_list()


def flags(r: ValidationResult) -> set[tuple[str, str]]:
    return set(r.run_flags.select("run_id", "flag").iter_rows())


# --------------------------------------------------------------------------- clean case

def test_clean_batch_passes_untouched():
    b = good_batch()
    r = validate(b)
    for tname in ("schedule_rev", "observation", "actual", "exception"):
        assert r.quarantine[tname].height == 0
        assert "_reason" in r.quarantine[tname].columns
    assert r.clean.counts() == b.counts()
    assert r.run_flags.height == 0
    assert r.run_flags.columns == ["run_id", "service_date", "flag", "detail"]


# --------------------------------------------------------------------------- row rules

def test_schedule_missing_key():
    s = sched(GOOD_SCHED).vstack(sched([(4, None, 200, 210)]))
    r = validate(batch(schedule_rev=s, observation=obs(GOOD_OBS)))
    assert reasons(r, "schedule_rev") == ["missing_key"]
    assert r.clean.get("schedule_rev").height == 3


def test_schedule_duplicate_keeps_first():
    s = sched(GOOD_SCHED + [(2, "B2", 61, 66)])
    r = validate(batch(schedule_rev=s, observation=obs(GOOD_OBS)))
    assert reasons(r, "schedule_rev") == ["duplicate"]
    assert r.quarantine["schedule_rev"]["station"].to_list() == ["B2"]
    assert "B" in r.clean.get("schedule_rev")["station"].to_list()


def test_schedule_dep_before_arr():
    s = sched([(1, "A", None, 0), (2, "B", 60, 55), (3, "C", 120, None)])
    r = validate(batch(schedule_rev=s, observation=obs(GOOD_OBS)))
    assert reasons(r, "schedule_rev") == ["sched_dep_before_arr"]


def test_multiple_reasons_joined():
    # duplicate (run_id, seq) AND dep before arr on the same row
    s = sched(GOOD_SCHED + [(2, "B", 60, 50)])
    r = validate(batch(schedule_rev=s, observation=obs(GOOD_OBS)))
    assert reasons(r, "schedule_rev") == ["duplicate;sched_dep_before_arr"]
    o = obs(GOOD_OBS + [("e1", 3, "DEP", None, 5000)])
    r = validate(batch(schedule_rev=sched(GOOD_SCHED), observation=o))
    assert reasons(r, "observation") == ["missing_time;delay_out_of_range;duplicate"]


def test_observation_rules():
    o = obs(GOOD_OBS + [("x1", 3, "DEP", None, 0), ("x2", 3, "DEP", 140, -500), ("e2", 2, "ARR", 70, 10)])
    r = validate(batch(schedule_rev=sched(GOOD_SCHED), observation=o))
    assert sorted(reasons(r, "observation")) == ["delay_out_of_range", "duplicate", "missing_time"]
    assert r.clean.get("observation").height == 4


def test_delay_range_bounds_inclusive_and_configurable():
    o = obs([("a", 1, "DEP", 0, -180), ("b", 2, "ARR", 60, 1440)])
    r = validate(batch(observation=o), mismatch_tol_min=10_000)
    assert r.quarantine["observation"].height == 0
    r = validate(batch(observation=o), delay_min_range=(0, 100))
    assert sorted(reasons(r, "observation")) == ["delay_out_of_range", "delay_out_of_range"]


def test_actual_rules():
    a = actual([(2, 70, 10, 10), (2, 71, 11, 11), (3, 130, 10, 2000), (4, 200, None, None)])
    r = validate(batch(schedule_rev=sched(GOOD_SCHED), actual=a, observation=obs(GOOD_OBS)))
    assert sorted(reasons(r, "actual")) == ["delay_out_of_range", "duplicate"]
    assert r.clean.get("actual").height == 2


def test_exception_missing_key():
    e = exc([(RUN, "diverted"), (None, "cancelled"), ("99999:2026-11-24", None)])
    r = validate(batch(exception=e))
    assert reasons(r, "exception") == ["missing_key", "missing_key"]
    assert r.clean.get("exception").height == 1


def test_non_validated_tables_pass_through_and_absent_tables_stay_absent():
    st = conform(pl.DataFrame({"code": ["A"], "name": ["Alpha"]}), "station")
    r = validate(batch(station=st))
    assert set(r.clean.frames) == {"station"}
    assert r.clean.get("station").height == 1


# --------------------------------------------------------------------------- run flags

def test_sched_backwards_flag_keeps_rows():
    s = sched([(1, "A", None, 100), (2, "B", 60, 65), (3, "C", 120, None)])
    r = validate(batch(schedule_rev=s, observation=obs(GOOD_OBS)), mismatch_tol_min=10_000)
    assert (RUN, "sched_backwards") in flags(r)
    assert r.clean.get("schedule_rev").height == 3
    assert r.quarantine["schedule_rev"].height == 0


def test_actual_backwards_flag():
    o = obs([("e1", 1, "DEP", 5, 5), ("e2", 2, "ARR", 70, 10), ("e3", 2, "DEP", 68, 3), ("e4", 3, "ARR", 130, 10)])
    r = validate(batch(schedule_rev=sched(GOOD_SCHED), observation=o))
    assert (RUN, "actual_backwards") in flags(r)
    assert r.clean.get("observation").height == 4
    detail = r.run_flags.filter(pl.col("flag") == "actual_backwards")["detail"].item()
    assert detail == "1"


def test_actual_backwards_orders_arr_before_dep_regardless_of_row_order():
    o = obs(list(reversed(GOOD_OBS)))
    r = validate(batch(schedule_rev=sched(GOOD_SCHED), observation=o))
    assert r.run_flags.height == 0


def test_delay_mismatch_flag_with_count():
    o = obs([("e1", 1, "DEP", 5, 5), ("e2", 2, "ARR", 70, 2), ("e3", 2, "DEP", 75, 3), ("e4", 3, "ARR", 130, 11)])
    r = validate(batch(schedule_rev=sched(GOOD_SCHED), observation=o))
    row = r.run_flags.filter(pl.col("flag") == "delay_mismatch")
    assert row["detail"].to_list() == ["2"]  # e2 (8 off) and e3 (7 off); e4 within 1 min tol
    assert row["service_date"].to_list() == [D]
    r = validate(batch(schedule_rev=sched(GOOD_SCHED), observation=o), mismatch_tol_min=10)
    assert r.run_flags.filter(pl.col("flag") == "delay_mismatch").height == 0


def test_no_actuals_flag():
    other = "11111:2026-11-24"
    b = batch(schedule_rev=sched(GOOD_SCHED).vstack(sched(GOOD_SCHED, run=other)), observation=obs(GOOD_OBS))
    r = validate(b)
    assert flags(r) == {(other, "no_actuals")}
    # an exception for the silent run suppresses the flag
    b.put("exception", exc([(other, "cancelled")]))
    assert validate(b).run_flags.height == 0
    # so does an actual row with a time
    b2 = batch(schedule_rev=sched(GOOD_SCHED, run=other), actual=actual([(2, 70, 10, 10)], run=other))
    assert validate(b2).run_flags.height == 0


def test_exception_with_actuals_flag():
    b = good_batch()
    b.put("exception", exc([(RUN, "cancelled")]))
    r = validate(b)
    row = r.run_flags.filter(pl.col("flag") == "exception_with_actuals")
    assert row["run_id"].to_list() == [RUN]
    assert row["detail"].to_list() == ["4"]
    # non-cancel exceptions do not trigger
    b.put("exception", exc([(RUN, "diverted")]))
    assert validate(b).run_flags.height == 0
