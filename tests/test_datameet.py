from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import polars as pl
import pytest

from tle.core.schema import TABLES
from tle.ingest.datameet import DatameetAdapter

FIX = Path(__file__).parent / "fixtures" / "datameet_railways"
ING = datetime(2026, 11, 26, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def loaded():
    a = DatameetAdapter()
    return a, a.load(str(FIX), ingested_at=ING)


def test_schemas(loaded):
    _, b = loaded
    assert dict(b.get("station").schema) == TABLES["station"]
    assert dict(b.get("edge").schema) == TABLES["edge"]


def test_lon_lat_order_and_null_geometry(loaded):
    _, b = loaded
    st = {r["code"]: r for r in b.get("station").iter_rows(named=True)}
    assert st["NDLS"]["lat"] == pytest.approx(28.6430) and st["NDLS"]["lon"] == pytest.approx(77.2195)
    assert st["GWL"]["lat"] == pytest.approx(26.2183)
    assert st["AGC"]["lat"] is None and st["AGC"]["lon"] is None
    assert st["AGC"]["state"] == "Uttar Pradesh" and st["AGC"]["zone"] == "NCR"


def test_dedupe_and_code_normalisation(loaded):
    a, b = loaded
    st = b.get("station")
    assert st["code"].n_unique() == st.height
    assert "GWL" in st["code"].to_list()  # " gwl " -> GWL
    ndls = st.filter(pl.col("code") == "NDLS").row(0, named=True)
    assert ndls["name"] == "New Delhi"  # the copy with coordinates wins
    assert a.stats["station_duplicates_dropped"] == 1
    # station only present in schedules gets a name-only row
    assert st.filter(pl.col("code") == "XYZ")["name"].to_list() == ["Xyz Halt"]
    assert st["source"].unique().to_list() == ["datameet"]


def test_edge_counts(loaded):
    _, b = loaded
    e = {(r["from_code"], r["to_code"]): r for r in b.get("edge").iter_rows(named=True)}
    # 1001 NDLS-AGC-GWL, 1002 NDLS-agc, 1003 listed shuffled but ids give NDLS-AGC-XYZ
    assert e[("NDLS", "AGC")]["n_trains"] == 3
    assert e[("AGC", "GWL")]["n_trains"] == 1
    assert e[("AGC", "XYZ")]["n_trains"] == 1
    assert ("AGC", "NDLS") not in e
    assert all(r["km"] is None for r in e.values())


def test_missing_files(tmp_path):
    a = DatameetAdapter()
    b = a.load(str(tmp_path), ingested_at=ING)
    assert b.get("station").height == 0 and b.get("edge").height == 0
    assert a.stats["stations_file_missing"] == 1 and a.stats["schedules_file_missing"] == 1
