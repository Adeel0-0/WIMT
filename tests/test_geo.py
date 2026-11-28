"""Geo backend tests (card C31): coordinate cleaning, placement math, geo routes."""
from __future__ import annotations

import json
import math
from datetime import timedelta

import polars as pl
import pytest
from fastapi.testclient import TestClient
from pydantic import TypeAdapter

from tle.api.app import create_app
from tle.geo.place import bearing_deg, fraction, place_runs, track
from tle.geo.stations import (
    build_table, corridor_outliers, geo_stations, haversine_km, load_coords, neighbour_outliers,
)
from tle.ingest.datameet import DatameetAdapter
from tle.serve.contract import BZA_CORRIDOR, CorridorStation, GeoRun, GeoStation, RunSummary
from tle.serve.fake import DEFAULT_START, FakeEngine

# Real datameet coordinates for the BZA corridor (stations.json, CC0), rounded.
CORRIDOR_COORDS = {
    "NDD": (16.898297, 81.675504), "TDD": (16.809961, 81.526314), "EE": (16.717816, 81.119762),
    "BZA": (16.518262, 80.618648), "TEL": (16.242409, 80.640413), "BPP": (15.908614, 80.468425),
    "CLX": (15.830755, 80.353602), "OGL": (15.498064, 80.057404),
}
AT = (DEFAULT_START + timedelta(minutes=50)).isoformat().replace("+00:00", "Z")


def _stations_df(coords: dict[str, tuple[float, float] | None]) -> pl.DataFrame:
    rows = [{"code": c, "name": c.title(), "lat": v[0] if v else None, "lon": v[1] if v else None}
            for c, v in coords.items()]
    return pl.DataFrame(rows, schema={"code": pl.Utf8, "name": pl.Utf8, "lat": pl.Float64, "lon": pl.Float64})


def _table(coords=CORRIDOR_COORDS, **kw):
    return build_table(_stations_df(coords), **kw)


# -- coordinate order & cleaning ------------------------------------------------------------
def test_geojson_lon_lat_order_through_adapter(tmp_path):
    doc = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [80.618648, 16.518262]},
         "properties": {"code": "BZA", "name": "VIJAYAWADA JN"}},
        {"type": "Feature", "geometry": None, "properties": {"code": "XX-NULL", "name": "x"}},
    ]}
    (tmp_path / "stations.json").write_text(json.dumps(doc), encoding="utf-8")
    df = DatameetAdapter().load(str(tmp_path), ingested_at=DEFAULT_START).frames["station"]
    t = build_table(df)
    bza = t.get("BZA")
    assert (bza.lat, bza.lon) == (16.518262, 80.618648)   # lat 16, lon 80 — not swapped
    assert "XX-NULL" not in t and t.stats["clean"] == 1


def test_outside_india_bbox_excluded():
    t = _table({**CORRIDOR_COORDS, "SWAP": (80.6, 16.5), "ZERO": (0.0, 0.0)})
    assert t.excluded == {"SWAP": "outside_india_bbox", "ZERO": "outside_india_bbox"}
    assert "SWAP" not in t and len(t) == 8


def test_neighbour_outlier_filter():
    coords = {k: v for k, v in CORRIDOR_COORDS.items()}
    coords["BAD"] = (24.0, 73.0)                           # Rajasthan, but linked to BZA/TEL
    edges = [("BZA", "BAD", 30.0), ("BAD", "TEL", 25.0), ("BZA", "TEL", 30.0), ("EE", "BZA", 45.0)]
    out = neighbour_outliers(coords, edges)
    assert out == {"BAD": "far_from_all_neighbours"}
    # an express hop: far (> 100 km) but plausible at the scheduled time -> kept
    edges2 = [("BZA", "OGL", 120.0), ("OGL", "EE", 150.0)]
    assert neighbour_outliers(coords, edges2) == {}
    t = _table({**CORRIDOR_COORDS, "BAD": (24.0, 73.0)},
               edges=pl.DataFrame({"from_station": [e[0] for e in edges], "to_station": [e[1] for e in edges],
                                   "sched_run_min_med": [e[2] for e in edges]}))
    assert "BAD" not in t and t.excluded["BAD"] == "far_from_all_neighbours"


def test_corridor_outliers_and_distances():
    c = dict(CORRIDOR_COORDS)
    assert corridor_outliers(BZA_CORRIDOR, c) == {}
    c["TEL"] = (20.0, 85.0)
    assert corridor_outliers(BZA_CORRIDOR, c) == {"TEL": "far_from_corridor_neighbours"}
    assert 25 < haversine_km(*CORRIDOR_COORDS["BZA"], *CORRIDOR_COORDS["TEL"]) < 35


def test_aliases_only_borrow_existing_coords():
    t = _table(overrides={"aliases": {"VJA": "BZA", "NOPE": "MISSING"}})
    assert t.aliases == {"VJA": "BZA"}
    assert (t.get("VJA").lat, t.get("VJA").lon) == (t.get("BZA").lat, t.get("BZA").lon)
    assert "NOPE" not in t


def test_geo_stations_order_dedupe_missing():
    t = _table()
    got = geo_stations(["tel", "BZA", "TEL", "XXXX"], t)
    assert [g.station for g in got] == ["TEL", "BZA"]


def test_load_coords_from_lake(tmp_path):
    from tle.ingest.base import EventBatch
    from tle.lake import write_batch

    b = EventBatch("datameet")
    b.put("station", _stations_df(CORRIDOR_COORDS).with_columns(pl.lit("datameet").alias("source")))
    write_batch(b, tmp_path)
    t = load_coords(tmp_path, refresh=True)
    assert len(t) == 8 and load_coords(tmp_path) is t      # cached


# -- placement math ----------------------------------------------------------------------
def test_bearing_cardinal_directions():
    assert bearing_deg(16.0, 80.0, 17.0, 80.0) == 0.0
    assert bearing_deg(16.0, 80.0, 15.0, 80.0) == 180.0
    assert 89.0 < bearing_deg(16.0, 80.0, 16.0, 81.0) < 90.5
    assert 269.5 < bearing_deg(16.0, 80.0, 16.0, 79.0) < 271.0
    assert bearing_deg(16.0, 80.0, 16.0, 80.0) is None


def test_fraction_both_directions_and_clamp():
    assert fraction(15, 10, 20) == 0.5
    assert fraction(15, 20, 10) == 0.5            # up direction: offsets decrease
    assert fraction(99, 10, 20) == 1.0 and fraction(-5, 10, 20) == 0.0
    assert fraction(10, 10, 10) == 0.0


def _rs(frm, to, pos, direction="down", **kw):
    return RunSummary(run_id=f"1:{frm}", train_no="1", direction=direction, from_station=frm,
                      to_station=to, position=pos, delay_min=0.0, tier="FRESH", **kw)


LAYOUT = [CorridorStation(station="BZA", offset_min=0.0), CorridorStation(station="TEL", offset_min=30.0),
          CorridorStation(station="OGL", offset_min=120.0)]


def test_place_runs_interpolates_and_bears():
    t = _table()
    stats: dict = {}
    g = place_runs([_rs("BZA", "TEL", 15.0), _rs("TEL", "BZA", 15.0, "up")], t, LAYOUT, stats)
    bza, tel = t.get("BZA"), t.get("TEL")
    mid = ((bza.lat + tel.lat) / 2, (bza.lon + tel.lon) / 2)
    for r in g:
        assert math.isclose(r.lat, mid[0], abs_tol=1e-6) and math.isclose(r.lon, mid[1], abs_tol=1e-6)
    assert 170 < g[0].bearing_deg < 180          # BZA -> TEL heads (nearly) south
    assert g[1].bearing_deg > 350 or g[1].bearing_deg < 10   # TEL -> BZA heads (nearly) north
    assert stats == {"placed": 2, "skipped_no_coords": 0, "skipped_codes": []}
    assert g[0].position == 15.0 and g[0].position_inferred is True


def test_place_runs_edge_cases_and_missing_coords():
    t = _table({k: v for k, v in CORRIDOR_COORDS.items() if k != "OGL"})
    stats: dict = {}
    g = place_runs([
        _rs("TEL", None, 30.0),                      # at last stop
        _rs("GNT", "BZA", 0.0),                      # approaching from off-corridor
        _rs("TEL", "OGL", 60.0),                     # OGL has no coords -> skipped
    ], t, LAYOUT, stats)
    assert [(r.from_station, r.lat) for r in g] == [("TEL", t.get("TEL").lat), ("GNT", t.get("BZA").lat)]
    assert g[0].bearing_deg is None and g[1].bearing_deg is None
    assert stats["skipped_no_coords"] == 1 and stats["skipped_codes"] == ["OGL"]


def test_track_linestring_lon_lat():
    t = _table({k: v for k, v in CORRIDOR_COORDS.items() if k != "EE"})
    ls = track(BZA_CORRIDOR, t)
    assert ls["type"] == "LineString" and len(ls["coordinates"]) == 7
    assert ls["coordinates"][2] == [t.get("BZA").lon, t.get("BZA").lat]


# -- routes (FakeEngine + fixture coords) ---------------------------------------------------
@pytest.fixture
def client():
    app = create_app(FakeEngine(), tick_s=0.02, heartbeat_s=0.05)
    app.state.geo_coords = _table()
    with TestClient(app) as c:
        yield c


def test_route_stations_default_and_subset(client):
    r = client.get("/api/v1/geo/stations")
    assert r.status_code == 200
    body = TypeAdapter(list[GeoStation]).validate_python(r.json())
    assert [g.station for g in body] == BZA_CORRIDOR and "X-Geo-Missing" not in r.headers
    r = client.get("/api/v1/geo/stations", params={"stations": "BZA,XYZ"})
    assert [g["station"] for g in r.json()] == ["BZA"] and r.headers["X-Geo-Missing"] == "XYZ"


def test_route_runs_with_fake_engine(client):
    r = client.get("/api/v1/geo/runs", params={"at": AT})
    assert r.status_code == 200, r.text
    runs = TypeAdapter(list[GeoRun]).validate_python(r.json())
    summ = client.get("/api/v1/corridor/runs", params={"at": AT}).json()
    assert len(runs) == len(summ) > 0 and r.headers["X-Geo-Skipped"] == "0"
    lats = [v[0] for v in CORRIDOR_COORDS.values()]
    lons = [v[1] for v in CORRIDOR_COORDS.values()]
    for g in runs:
        assert min(lats) - 1e-6 <= g.lat <= max(lats) + 1e-6
        assert min(lons) - 1e-6 <= g.lon <= max(lons) + 1e-6
    assert client.get("/api/v1/geo/runs").status_code == 422           # at or session required
    assert client.get("/api/v1/geo/runs", params={"session": "nope"}).status_code == 404
    assert client.get("/api/v1/geo/runs", params={"at": AT, "stations": "XXX"}).status_code == 422


def test_route_runs_with_session(client):
    sid = client.post("/api/v1/replay/sessions", json={}).json()
    sid = sid.get("session_id") or sid.get("id")
    r = client.get("/api/v1/geo/runs", params={"session": sid})
    assert r.status_code == 200, r.text


def test_route_runs_missing_coords_skips(client):
    client.app.state.geo_coords = _table({k: v for k, v in CORRIDOR_COORDS.items() if k not in ("BZA",)})
    r = client.get("/api/v1/geo/runs", params={"at": AT})
    total = len(client.get("/api/v1/corridor/runs", params={"at": AT}).json())
    assert r.status_code == 200
    assert len(r.json()) + int(r.headers["X-Geo-Skipped"]) == total
    assert "BZA" in r.headers["X-Geo-Missing"]


def test_route_track(client):
    r = client.get("/api/v1/geo/track")
    body = r.json()
    assert body["type"] == "LineString" and len(body["coordinates"]) == 8
    assert body["coordinates"][0] == [CORRIDOR_COORDS["NDD"][1], CORRIDOR_COORDS["NDD"][0]]
    r = client.get("/api/v1/geo/track", params={"stations": "OGL,BZA"})
    assert [c[1] for c in r.json()["coordinates"]] == [CORRIDOR_COORDS["BZA"][0], CORRIDOR_COORDS["OGL"][0]]
