from __future__ import annotations

from datetime import date, datetime, timezone

import duckdb
import polars as pl
import pytest

from tle.core.schema import TABLES, conform
from tle.ingest.base import EventBatch
from tle.lake import (
    duckdb_view, read_manifest, scan, update_manifest, write_batch, write_quarantine,
)

D1, D2, D3 = date(2026, 11, 24), date(2026, 11, 25), date(2026, 11, 26)
T0 = datetime(2026, 11, 24, 6, 0, tzinfo=timezone.utc)


def _obs(rows: list[tuple[str, date, int]], source: str = "src_a") -> pl.DataFrame:
    return conform(pl.DataFrame({
        "event_id": [r[0] for r in rows],
        "source": [source] * len(rows),
        "run_id": [f"12728:{r[1].isoformat()}" for r in rows],
        "service_date": [r[1] for r in rows],
        "seq": [r[2] for r in rows],
        "station": ["SC"] * len(rows),
        "event": ["ARR"] * len(rows),
        "occurred_at": [T0] * len(rows),
        "reported": [True] * len(rows),
        "quality": [0.9] * len(rows),
        "delay_min": [5] * len(rows),
    }), "observation")


def _actual(rows: list[tuple[str, int]], sd: date = D1) -> pl.DataFrame:
    return conform(pl.DataFrame({
        "run_id": [r[0] for r in rows], "service_date": [sd] * len(rows),
        "seq": [r[1] for r in rows], "station": ["SC"] * len(rows),
        "act_arr": [T0] * len(rows), "source": ["src_a"] * len(rows),
    }), "actual")


def _batch(source: str = "src_a") -> EventBatch:
    b = EventBatch(source=source)
    b.put("observation", _obs([("e1", D1, 1), ("e2", D1, 2), ("e3", D2, 1)], source))
    b.put("actual", _actual([("12728:2026-11-24", 1), ("12728:2026-11-24", 2)]))
    b.put("station", pl.DataFrame({"code": ["SC", "BZA"], "name": ["Secunderabad", "Vijayawada"],
                                   "source": [source, source]}))
    return b


def test_partition_paths_exist(tmp_path):
    counts = write_batch(_batch(), tmp_path)
    assert counts == {"observation": 3, "actual": 2, "station": 2}
    ev = tmp_path / "events" / "observation"
    assert (ev / "service_date=2026-11-24" / "source=src_a" / "part-0.parquet").exists()
    assert (ev / "service_date=2026-11-25" / "source=src_a" / "part-0.parquet").exists()
    assert (tmp_path / "ref" / "station" / "source=src_a" / "part-0.parquet").exists()
    assert not list(tmp_path.rglob("*.tmp"))
    # partition columns are not stored inside the files
    inner = pl.read_parquet(ev / "service_date=2026-11-24" / "source=src_a" / "part-0.parquet",
                            hive_partitioning=False)
    assert "service_date" not in inner.columns and "source" not in inner.columns


def test_idempotent_double_write(tmp_path):
    write_batch(_batch(), tmp_path)
    write_batch(_batch(), tmp_path)
    assert scan(tmp_path, "observation").collect().height == 3
    assert scan(tmp_path, "actual").collect().height == 2
    assert scan(tmp_path, "station").collect().height == 2
    files = list((tmp_path / "events" / "observation").rglob("*.parquet"))
    assert len(files) == 2


def test_rewrite_replaces_partition(tmp_path):
    write_batch(_batch(), tmp_path)
    b = EventBatch(source="src_a")
    b.put("observation", _obs([("e9", D1, 7)]))
    write_batch(b, tmp_path, mode="replace")
    df = scan(tmp_path, "observation", dates=[D1]).collect()
    assert df["event_id"].to_list() == ["e9"]
    # other date untouched
    assert scan(tmp_path, "observation", dates=[D2]).collect().height == 1


def test_merge_upserts_across_batches(tmp_path):
    # pjay_live splits one service_date over several files: later batches must add, not erase.
    write_batch(_batch(), tmp_path)
    before = scan(tmp_path, "observation", dates=[D1]).collect()
    b = EventBatch(source="src_a")
    b.put("observation", _obs([("e9", D1, 7), (before["event_id"][0], D1, 99)]))
    write_batch(b, tmp_path)
    after = scan(tmp_path, "observation", dates=[D1]).collect()
    assert sorted(after["event_id"].to_list()) == sorted(before["event_id"].to_list() + ["e9"])
    write_batch(b, tmp_path)  # idempotent
    assert scan(tmp_path, "observation", dates=[D1]).collect().height == after.height


def test_scan_filters(tmp_path):
    write_batch(_batch("src_a"), tmp_path)
    b = EventBatch(source="src_b")
    b.put("observation", _obs([("x1", D1, 1), ("x2", D3, 1)], "src_b"))
    write_batch(b, tmp_path)

    assert scan(tmp_path, "observation").collect().height == 5
    assert scan(tmp_path, "observation", dates=[D1]).collect().height == 3
    assert scan(tmp_path, "observation", dates=(D2, D3)).collect().height == 2
    assert scan(tmp_path, "observation", dates=(D1, D2), sources=["src_b"]).collect().height == 1
    got = scan(tmp_path, "observation", sources=["src_b"]).collect()
    assert set(got["source"]) == {"src_b"}
    assert set(got["service_date"]) == {D1, D3}
    assert scan(tmp_path, "observation", sources=["nope"]).collect().height == 0
    assert scan(tmp_path, "station", sources=["src_a"]).collect().height == 2


@pytest.mark.parametrize("table", list(TABLES))
def test_scan_dtypes_canonical(tmp_path, table):
    write_batch(_batch(), tmp_path)
    lf = scan(tmp_path, table)
    assert dict(lf.collect_schema()) == TABLES[table]
    assert dict(lf.collect().schema) == TABLES[table]


def test_scan_values_roundtrip(tmp_path):
    write_batch(_batch(), tmp_path)
    # Compare instants as epoch ms: materialising tz-aware datetimes into Python needs the
    # tzdata package, which is not installed on Windows here.
    row = (scan(tmp_path, "observation", dates=[D1]).sort("seq")
           .with_columns(pl.col("occurred_at").dt.epoch("ms").alias("occ_ms"))
           .select("source", "service_date", "occ_ms", "delay_min", "seq")
           .collect().row(0, named=True))
    assert row["source"] == "src_a" and row["service_date"] == D1
    assert row["occ_ms"] == int(T0.timestamp() * 1000)
    assert row["delay_min"] == 5 and row["seq"] == 1


def test_missing_table_empty(tmp_path):
    lf = scan(tmp_path / "nothing", "exception")
    assert dict(lf.collect_schema()) == TABLES["exception"]
    assert lf.collect().height == 0


def test_dedupe_within_batch(tmp_path):
    b = EventBatch(source="src_a")
    b.put("observation", _obs([("e1", D1, 1), ("e1", D1, 1), ("e2", D1, 2)]))
    b.put("actual", _actual([("r1", 1), ("r1", 1), ("r1", 2)]))
    b.put("schedule_rev", pl.DataFrame({"run_id": ["r1", "r1"], "service_date": [D1, D1],
                                        "seq": [1, 1], "station": ["SC", "SC"]}))
    b.put("exception", pl.DataFrame({"run_id": ["r1", "r1", "r1"], "service_date": [D1] * 3,
                                     "kind": ["cancelled", "cancelled", "diverted"]}))
    counts = write_batch(b, tmp_path)
    assert counts == {"observation": 2, "actual": 2, "schedule_rev": 1, "exception": 2}
    assert scan(tmp_path, "exception").collect().height == 2


def test_source_mismatch_rejected(tmp_path):
    b = EventBatch(source="src_a")
    b.put("observation", _obs([("e1", D1, 1)], source="other"))
    with pytest.raises(ValueError):
        write_batch(b, tmp_path)


def test_empty_batch_writes_nothing(tmp_path):
    b = EventBatch(source="src_a")
    b.put("observation", pl.DataFrame(schema=TABLES["observation"]))
    assert write_batch(b, tmp_path) == {}
    assert write_batch(EventBatch(source="src_a"), tmp_path) == {}
    assert not list(tmp_path.rglob("*.parquet"))


def test_quarantine_requires_reason(tmp_path):
    df = pl.DataFrame({"run_id": ["r1"], "seq": [1]})
    with pytest.raises(ValueError):
        write_quarantine(df, "observation", "src_a", tmp_path, D3)
    n = write_quarantine(df.with_columns(pl.lit("bad time").alias("_reason")),
                         "observation", "src_a", tmp_path, D3)
    assert n == 1
    p = tmp_path / "quarantine" / "observation" / "source=src_a" / "ingested=2026-11-26" / "part-0.parquet"
    assert pl.read_parquet(p, hive_partitioning=False)["_reason"].to_list() == ["bad time"]
    assert write_quarantine(df.clear().with_columns(pl.lit("x").alias("_reason")),
                            "observation", "src_a", tmp_path, D2) == 0


def test_duckdb_view_count(tmp_path):
    write_batch(_batch(), tmp_path)
    con = duckdb.connect()
    duckdb_view(con, tmp_path, "observation")
    assert con.execute("select count(*) from observation").fetchone()[0] == 3
    n = con.execute("select count(*) from observation where service_date = DATE '2026-11-24' "
                    "and source = 'src_a'").fetchone()[0]
    assert n == 2
    cols = [r[0] for r in con.execute("describe observation").fetchall()]
    assert cols == list(TABLES["observation"])
    duckdb_view(con, tmp_path, "station", name="st")
    assert con.execute("select count(*) from st").fetchone()[0] == 2
    duckdb_view(con, tmp_path, "exception")
    assert con.execute("select count(*) from exception").fetchone()[0] == 0


def test_manifest(tmp_path):
    assert read_manifest(tmp_path) == {}
    update_manifest(tmp_path, "src_a", {"rows": 3})
    update_manifest(tmp_path, "src_a", {"files": 2})
    m = read_manifest(tmp_path)
    assert m["src_a"]["rows"] == 3 and m["src_a"]["files"] == 2
    assert datetime.fromisoformat(m["src_a"]["updated_at"]).tzinfo is not None
