from __future__ import annotations

import zipfile
from datetime import date, datetime, timezone
from pathlib import Path

import polars as pl
import pytest

from tle.core.schema import TABLES
from tle.core.timeutil import resolve_rollover
from tle.ingest.iitkgp import IitkgpAdapter

FIX = Path(__file__).parent / "fixtures" / "iitkgp_archive"
ING = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)


def utc(*a) -> datetime:
    return datetime(*a, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def batch():
    return IitkgpAdapter().load(str(FIX), ingested_at=ING)


def _row(df: pl.DataFrame, run_id: str, station: str) -> dict:
    r = df.filter((pl.col("run_id") == run_id) & (pl.col("station") == station))
    assert r.height == 1, (run_id, station, r)
    return r.row(0, named=True)


def test_schemas_conform(batch):
    for t in ("schedule_rev", "observation", "actual", "station", "edge"):
        assert dict(batch.get(t).schema) == TABLES[t], t
    assert batch.counts()["schedule_rev"] == 7


def test_zip_and_directory_identical(tmp_path, batch):
    z = tmp_path / "Indian-Railway-Network-and-Delays.zip"
    with zipfile.ZipFile(z, "w") as zf:
        for f in FIX.iterdir():
            zf.write(f, f"Indian-Railway-Network-and-Delays/{f.name}")  # nested folder like real zips
    a = IitkgpAdapter()
    zb = a.load(str(z), ingested_at=ING)
    assert not any(tmp_path.glob("**/*.csv")), "must not extract to disk"
    for t in ("schedule_rev", "observation", "actual", "station", "edge"):
        assert zb.get(t).equals(batch.get(t)), t


def test_overnight_rollover_and_ist_to_utc(batch):
    s = batch.get("schedule_rev")
    run = "12345:2024-09-01"
    # 22:30 IST 1 Sep = 17:00 UTC
    assert _row(s, run, "NDLS")["sched_dep"] == utc(2024, 9, 1, 17, 0)
    assert _row(s, run, "AGC")["sched_arr"] == utc(2024, 9, 1, 17, 40)  # 23:10 IST
    # 00:25 IST is the next IST day (2 Sep) -> 18:55 UTC on 1 Sep
    assert _row(s, run, "GWL")["sched_arr"] == utc(2024, 9, 1, 18, 55)
    assert _row(s, run, "BPL")["sched_arr"] == utc(2024, 9, 1, 23, 30)  # 05:00 IST 2 Sep
    # equivalent to the contract helper
    expected = resolve_rollover(date(2024, 9, 1), [None, 22 * 60 + 30, 23 * 60 + 10, 23 * 60 + 15, 25, 30, 300, None])
    got = s.filter(pl.col("run_id") == run).sort("seq").select("sched_arr", "sched_dep").rows()
    assert [x for pair in got for x in pair] == expected

    a = batch.get("actual")
    assert _row(a, run, "GWL")["act_arr"] == utc(2024, 9, 1, 19, 15)  # 00:45 IST 2 Sep
    # actual crosses midnight while the schedule does not: 22:30 sched, +100 min -> 00:10 IST next day
    r = _row(a, "12345:2024-09-02", "NDLS")
    assert r["act_dep"] == utc(2024, 9, 2, 18, 40)
    assert r["dep_delay_min"] == 100


def test_raw_delay_kept_even_if_inconsistent(batch):
    r = _row(batch.get("actual"), "12345:2024-09-01", "BPL")
    assert r["act_arr"] == utc(2024, 9, 1, 23, 29)  # 04:59 vs sched 05:00
    assert r["arr_delay_min"] == 0


def test_placeholders_become_null(batch):
    s, a = batch.get("schedule_rev"), batch.get("actual")
    run = "12345:2024-09-01"
    assert _row(s, run, "NDLS")["sched_arr"] is None  # "Source"
    assert _row(s, run, "BPL")["sched_dep"] is None  # "Destination"
    assert _row(a, run, "BPL")["act_dep"] is None  # "--"
    assert _row(a, run, "NDLS")["arr_delay_min"] is None  # ""
    b = _row(a, "99999:2024-09-02", "BBB")
    assert b["act_arr"] is None and b["arr_delay_min"] is None  # "NA"
    assert b["dep_delay_min"] == 15  # "+15 min"


def test_seq_join_and_fallback(batch):
    s = batch.get("schedule_rev")
    # file order is NDLS, GWL, AGC, BPL but route serials give NDLS=1, AGC=2, GWL=3, BPL=4
    r = s.filter(pl.col("run_id") == "12345:2024-09-01").sort("seq")
    assert r["station"].to_list() == ["NDLS", "AGC", "GWL", "BPL"]
    assert r["stop_kind"].to_list() == ["origin", "passenger", "passenger", "terminus"]
    assert r["train_name"].unique().to_list() == ["TEST EXPRESS"]
    # train not in route file: row order, code upper-cased
    f = s.filter(pl.col("run_id") == "99999:2024-09-02").sort("seq")
    assert f["station"].to_list() == ["AAA", "BBB"] and f["seq"].to_list() == [1, 2]


def test_stats_count_failures(batch):
    a = IitkgpAdapter()
    a.load(str(FIX), ingested_at=ING)
    assert a.stats["sch_time_parse_fail"] == 1  # "abc"
    assert a.stats["runs"] == 3
    assert a.stats["runs_seq_fallback_row_order"] == 1
    assert a.stats["date_parse_fail"] == 0


def test_observation_fields(batch):
    o = batch.get("observation")
    assert set(o["event"].unique()) == {"ARR", "DEP"}
    assert o.height == 9
    assert o["availability"].unique().to_list() == ["unknown"]
    assert o["available_at"].null_count() == o.height
    assert o["ingested_at"].unique().to_list() == [ING]
    assert o["event_id"].n_unique() == o.height
    # idempotent ids
    again = IitkgpAdapter().load(str(FIX), ingested_at=ING).get("observation")
    assert again["event_id"].to_list() == o["event_id"].to_list()


def test_station_zone_join(batch):
    st = batch.get("station")
    zones = dict(st.select("code", "zone").rows())
    assert zones["NDLS"] == "NR" and zones["GWL"] == "NCR" and zones["AAA"] is None
    assert dict(st.select("code", "name").rows())["AGC"] == "AGRA CANTT"
    assert st["code"].n_unique() == st.height
    assert st["source"].unique().to_list() == ["iitkgp"]


def test_edges(batch):
    e = batch.get("edge").sort("from_code")
    assert e.rows() == [("AGC", "GWL", 118.5, 80, "iitkgp"), ("NDLS", "AGC", 195.0, 120, "iitkgp")]


def test_full_datetime_and_from_frames():
    delays = pl.DataFrame({
        "train": ["111"], "date": ["2024-09-05"], "station": ["X"],
        "sch_arr": ["05-09-2024 23:10"], "act_arr": ["2024-09-06 00:25:00"], "arr_delay": ["75"],
        "sch_dep": [None], "act_dep": [None], "dep_delay": [None],
    })
    b = IitkgpAdapter().from_frames(delays, ingested_at=ING)
    a = b.get("actual").row(0, named=True)
    assert a["run_id"] == "00111:2024-09-05"
    assert a["act_arr"] == utc(2024, 9, 5, 18, 55)
    assert b.get("schedule_rev").row(0, named=True)["sched_arr"] == utc(2024, 9, 5, 17, 40)
    assert b.get("edge").height == 0
