"""Tests for the pjay-in adapter. Fixtures are built in code with the real Arrow dtypes
(timestamp[ms, tz=+05:30], date32, int16 ...) and written as small parquet files."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from tle.core.schema import TABLES
from tle.ingest.pjay import PjayAdapter

IST = timezone(timedelta(hours=5, minutes=30))
UTC = timezone.utc
INGESTED = datetime(2026, 11, 26, 12, 0, tzinfo=UTC)

ARROW_SCHEMA = pa.schema([
    ("train_number", pa.string()), ("train_name", pa.string()), ("category", pa.string()),
    ("start_date", pa.date32()), ("status", pa.string()), ("seq", pa.int16()),
    ("station_code", pa.string()),
    ("scheduled_arrival", pa.timestamp("ms", tz="+05:30")),
    ("scheduled_departure", pa.timestamp("ms", tz="+05:30")),
    ("actual_arrival", pa.timestamp("ms", tz="+05:30")),
    ("actual_departure", pa.timestamp("ms", tz="+05:30")),
    ("arrival_reported", pa.bool_()), ("departure_reported", pa.bool_()),
    ("arrival_delay_min", pa.int32()), ("departure_delay_min", pa.int32()),
    ("run_quality", pa.float32()),
])


def G(batch, table):
    """Canonical frame with tz dropped from UTC columns (values stay UTC). Windows test
    envs may lack the tzdata package, so tz-aware values cannot become Python objects."""
    df = batch.get(table)
    return df.with_columns(
        pl.col(c).dt.replace_time_zone(None) for c, t in df.schema.items() if isinstance(t, pl.Datetime)
    )


def U(*a):
    """Naive datetime meaning UTC."""
    return datetime(*a)


def ist(y, m, d, hh, mm):
    return datetime(y, m, d, hh, mm, tzinfo=IST)


def row(train, start, status, seq, stn, sa=None, sd=None, aa=None, ad=None,
        ar=None, dr=None, adl=None, ddl=None, q=None, name="", cat=""):
    return dict(train_number=train, train_name=name, category=cat, start_date=start,
                status=status, seq=seq, station_code=stn, scheduled_arrival=sa,
                scheduled_departure=sd, actual_arrival=aa, actual_departure=ad,
                arrival_reported=ar, departure_reported=dr, arrival_delay_min=adl,
                departure_delay_min=ddl, run_quality=q)


def write(path, rows):
    pq.write_table(pa.Table.from_pylist(rows, schema=ARROW_SCHEMA), path)
    return str(path)


D25 = date(2025, 2, 8)
ROWS_2025 = [
    row("01595", D25, "completed", 1, "KAWR", sd=ist(2025, 2, 8, 8, 30), ad=ist(2025, 2, 8, 8, 32), ddl=2),
    row("01595", D25, "completed", 2, "CNO", sa=ist(2025, 2, 8, 8, 46), sd=ist(2025, 2, 8, 8, 48),
        aa=ist(2025, 2, 8, 8, 57), adl=11),
    row("01595", D25, "completed", 3, "MAO", sa=ist(2025, 2, 8, 9, 45), aa=ist(2025, 2, 8, 9, 41), adl=-4),
    row("3249", D25, "completed", 1, "PUNE", sd=ist(2025, 2, 8, 6, 0), ad=ist(2025, 2, 8, 6, 0), ddl=0),
    row("3249", D25, "completed", 4, "WENA", sa=ist(2025, 2, 8, 7, 0), sd=ist(2025, 2, 8, 7, 2)),
]

DL = date(2026, 11, 19)
FILE_DATE = date(2026, 11, 20)
ROWS_LIVE = [
    # Overnight run 12728: departs 19 Nov 22:00 IST, ends 20 Nov 02:10 IST; mixed reported.
    row("12728", DL, "completed", 1, "SC", sd=ist(2026, 11, 19, 22, 0), ad=ist(2026, 11, 19, 22, 5),
        dr=True, ddl=5, q=0.6, name="Godavari Exp", cat="Superfast"),
    row("12728", DL, "completed", 2, "KZJ", sa=ist(2026, 11, 19, 23, 50), sd=ist(2026, 11, 19, 23, 52),
        aa=ist(2026, 11, 20, 0, 1), ad=ist(2026, 11, 20, 0, 4), ar=True, dr=False, adl=11, ddl=12,
        q=0.6, name="Godavari Exp", cat="Superfast"),
    row("12728", DL, "completed", 3, "BZA", sa=ist(2026, 11, 20, 2, 10), aa=ist(2026, 11, 20, 2, 20),
        ar=False, adl=10, q=0.6, name="Godavari Exp", cat="Superfast"),
    # Cancelled run: no actuals.
    row("22691", DL, "cancelled", 1, "SBC", sd=ist(2026, 11, 19, 20, 0), q=0.0),
    row("22691", DL, "cancelled", 2, "NDLS", sa=ist(2026, 11, 21, 5, 0), q=0.0),
    # Partially cancelled run.
    row("17001", DL, "Partially Cancelled", 1, "HYB", sd=ist(2026, 11, 19, 10, 0),
        ad=ist(2026, 11, 19, 10, 0), dr=True, ddl=0, q=1.0),
    row("17001", DL, "Partially Cancelled", 2, "SC", sa=ist(2026, 11, 19, 10, 30), sd=ist(2026, 11, 19, 10, 35),
        q=1.0),
]


@pytest.fixture
def live_batch(tmp_path):
    p = write(tmp_path / f"{FILE_DATE.isoformat()}.parquet", ROWS_LIVE)
    return PjayAdapter("pjay_live").load(p, ingested_at=INGESTED)


@pytest.fixture
def b2025(tmp_path):
    p = write(tmp_path / "2025-02-08.parquet", ROWS_2025)
    return PjayAdapter("pjay_2025").load(p, ingested_at=INGESTED)


def test_schemas_conform(live_batch, b2025):
    for batch in (live_batch, b2025):
        for t in ("schedule_rev", "observation", "actual", "exception"):
            assert dict(batch.get(t).schema) == TABLES[t]
    assert live_batch.source == "pjay_live" and b2025.source == "pjay_2025"


def test_2025_sample_mapping(b2025):
    s = G(b2025, "schedule_rev").sort("run_id", "seq")
    assert s["run_id"].to_list()[:3] == ["01595:2025-02-08"] * 3
    assert s.filter(pl.col("train_no") == "03249").height == 2  # zero-padded
    # 08:30 IST -> 03:00 UTC
    first = s.row(0, named=True)
    assert first["sched_dep"] == U(2025, 2, 8, 3, 0)
    assert first["sched_arr"] is None
    assert s["stop_kind"].to_list() == ["origin", "passenger", "terminus", "origin", "passenger"]
    # empty strings -> null
    assert s["train_name"].null_count() == s.height and s["category"].null_count() == s.height

    o = G(b2025, "observation").sort("run_id", "seq", "event")
    assert o.select("seq", "event", "delay_min").rows() == [
        (1, "DEP", 2), (2, "ARR", 11), (3, "ARR", -4), (1, "DEP", 0)]
    assert o["occurred_at"][0] == U(2025, 2, 8, 3, 2)
    assert set(o["availability"]) == {"unknown"}
    assert o["available_at"].null_count() == o.height
    assert o["reported"].null_count() == o.height
    assert set(o["ingested_at"]) == {U(2026, 11, 26, 12, 0)}

    a = G(b2025, "actual").sort("run_id", "seq")
    wena = a.filter(pl.col("station") == "WENA").row(0, named=True)
    assert wena["act_arr"] is None and wena["act_dep"] is None
    assert a["known_at"].null_count() == a.height
    assert G(b2025, "exception").height == 0
    # label policy: archive source with unknown reported flag -> eligible iff an arrival exists
    assert a["label_eligible"].to_list() == a["act_arr"].is_not_null().to_list()
    assert not a.filter(pl.col("station") == "WENA")["label_eligible"].any()


def test_live_overnight_reported_and_availability(live_batch):
    o = G(live_batch, "observation").filter(pl.col("run_id") == "12728:2026-11-19").sort("seq", "event")
    assert o.select("seq", "event", "reported").rows() == [
        (1, "DEP", True), (2, "ARR", True), (2, "DEP", False), (3, "ARR", False)]
    # absolute timestamps across midnight: 00:01 IST on 20 Nov = 18:31 UTC on 19 Nov
    kzj_arr = o.filter((pl.col("seq") == 2) & (pl.col("event") == "ARR"))["occurred_at"][0]
    assert kzj_arr == U(2026, 11, 19, 18, 31)
    bza = o.filter(pl.col("seq") == 3)["occurred_at"][0]
    assert bza == U(2026, 11, 19, 20, 50)
    assert all(o["occurred_at"].diff().drop_nulls() > timedelta(0))
    # available at 00:00 IST of file_date+1 = 2026-11-20 18:30 UTC
    expect = U(2026, 11, 20, 18, 30)
    assert set(G(live_batch, "observation")["available_at"]) == {expect}
    assert set(G(live_batch, "observation")["availability"]) == {"published"}
    assert set(G(live_batch, "actual")["known_at"]) == {expect}
    assert set(G(live_batch, "exception")["available_at"]) == {expect}
    q = o["quality"].to_list()
    assert q == pytest.approx([0.6] * 4)


def test_live_names_and_stop_kinds(live_batch):
    s = G(live_batch, "schedule_rev")
    g = s.filter(pl.col("run_id") == "12728:2026-11-19").sort("seq")
    assert g["stop_kind"].to_list() == ["origin", "passenger", "terminus"]
    assert set(g["train_name"]) == {"Godavari Exp"} and set(g["category"]) == {"Superfast"}
    # 17001's last stop has a sched_dep (truncated run) -> passenger, not terminus
    h = s.filter(pl.col("run_id") == "17001:2026-11-19").sort("seq")
    assert h["stop_kind"].to_list() == ["origin", "passenger"]


def test_exceptions(live_batch):
    e = G(live_batch, "exception").sort("run_id")
    assert e.select("run_id", "kind").rows() == [
        ("17001:2026-11-19", "partially_cancelled"), ("22691:2026-11-19", "cancelled")]
    assert e["from_seq"].null_count() == 2 and e["to_seq"].null_count() == 2
    assert set(e["source"]) == {"pjay_live"}


def test_unknown_status_kind_kept_normalised():
    df = pl.DataFrame([row("12345", DL, "Short Terminated", 1, "AAA",
                           sd=datetime(2026, 11, 19, 1, 0, tzinfo=UTC))])
    b = PjayAdapter("pjay_live").from_frame(df, ingested_at=INGESTED, file_date=FILE_DATE)
    assert G(b, "exception")["kind"].to_list() == ["short_terminated"]


def test_label_eligible_only_reported_arrivals(live_batch):
    a = G(live_batch, "actual").sort("run_id", "seq")
    elig = a.filter(pl.col("label_eligible"))
    assert elig.select("run_id", "seq").rows() == [("12728:2026-11-19", 2)]
    assert (elig["arr_reported"] == True).all()  # noqa: E712


def test_event_ids_stable_and_unique(tmp_path):
    p = write(tmp_path / f"{FILE_DATE.isoformat()}.parquet", ROWS_LIVE)
    ad = PjayAdapter("pjay_live")
    o1 = ad.load(p, ingested_at=INGESTED).get("observation")
    o2 = ad.load(p, ingested_at=INGESTED + timedelta(days=3)).get("observation")
    assert o1["event_id"].to_list() == o2["event_id"].to_list()
    assert o1["event_id"].n_unique() == o1.height


def test_published_at_override_and_from_frame():
    pub = datetime(2026, 11, 21, 9, 0, tzinfo=IST)
    df = pl.DataFrame(ROWS_LIVE[:3])
    b = PjayAdapter("pjay_live").from_frame(df, ingested_at=INGESTED, published_at=pub)
    assert set(G(b, "observation")["available_at"]) == {U(2026, 11, 21, 3, 30)}
    # Same rows via file_date rule
    b2 = PjayAdapter("pjay_live").from_frame(df, ingested_at=INGESTED, file_date=FILE_DATE)
    assert set(G(b2, "actual")["known_at"]) == {U(2026, 11, 20, 18, 30)}
    assert G(b, "observation")["event_id"].to_list() == G(b2, "observation")["event_id"].to_list()


def test_live_requires_file_date_or_published_at(tmp_path):
    p = write(tmp_path / "pjay_live_sample.parquet", ROWS_LIVE)
    with pytest.raises(ValueError, match="published_at"):
        PjayAdapter("pjay_live").load(p, ingested_at=INGESTED)
    b = PjayAdapter("pjay_live").load(p, ingested_at=INGESTED, published_at=datetime(2026, 11, 21, tzinfo=UTC))
    assert G(b, "observation").height == 5


def test_directory_glob_derives_file_date_per_file(tmp_path):
    d = tmp_path / "data" / "2026" / "11"
    d.mkdir(parents=True)
    write(d / "2026-11-20.parquet", ROWS_LIVE[:3])
    write(d / "2026-11-21.parquet", ROWS_LIVE[3:])
    b = PjayAdapter("pjay_live").load(str(tmp_path / "data"), ingested_at=INGESTED)
    a = G(b, "actual")
    k = dict(a.group_by("run_id").agg(pl.col("known_at").first()).rows())
    assert k["12728:2026-11-19"] == U(2026, 11, 20, 18, 30)
    assert k["22691:2026-11-19"] == U(2026, 11, 21, 18, 30)
    g = PjayAdapter("pjay_live").load(str(d / "*.parquet"), ingested_at=INGESTED)
    assert G(g, "actual").height == len(ROWS_LIVE)


def test_bad_variant():
    with pytest.raises(ValueError):
        PjayAdapter("pjay")  # type: ignore[arg-type]
