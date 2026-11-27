"""Geo routes (card C31) — the Phase 7 geo contract in docs/BOARD.md.

  GET /api/v1/geo/stations?stations=              -> GeoStation[]  (codes with coordinates)
  GET /api/v1/geo/runs?stations=&at=|session=     -> GeoRun[]      (corridor runs placed on the map)
  GET /api/v1/geo/track?stations=                 -> {"type":"LineString","coordinates":[[lon,lat],…]}

`stations` defaults to BZA_CORRIDOR. Coordinates come from `app.state.geo_coords` when set
(tests inject a small table), else from the lake ref table `station` (datameet, CC0) under
the engine's lake (`engine.lake`) or $TLE_LAKE / data/lake. Codes without coordinates are
left out and listed in the `X-Geo-Missing` response header; `/geo/runs` also reports the
number of runs it could not place in `X-Geo-Skipped`. The track is straight segments between
stations, not track geometry.
"""
from __future__ import annotations

import os
from pathlib import Path

from fastapi import APIRouter, Request, Response

from tle.api.routes.v1 import At, Engine, Stations, _call
from tle.geo.place import place_runs, track
from tle.geo.stations import CoordTable, geo_stations, load_coords
from tle.serve.contract import GeoRun, GeoStation

router = APIRouter(prefix="/api/v1/geo", tags=["geo"])


def _coords(request: Request) -> CoordTable:
    table = getattr(request.app.state, "geo_coords", None)
    if table is None:
        engine = getattr(request.app.state, "engine", None)
        lake = getattr(engine, "lake", None) or os.environ.get("TLE_LAKE", "data/lake")
        table = load_coords(Path(lake))
        request.app.state.geo_coords = table
    return table


def _missing(response: Response, codes: list[str], table: CoordTable) -> None:
    miss = [c for c in codes if c not in table]
    if miss:
        response.headers["X-Geo-Missing"] = ",".join(miss)


@router.get("/stations", response_model=list[GeoStation])
def stations(request: Request, response: Response, codes: Stations):
    table = _coords(request)
    _missing(response, codes, table)
    return geo_stations(codes, table)


@router.get("/runs", response_model=list[GeoRun])
def runs(request: Request, response: Response, engine: Engine, codes: Stations, at: At):
    table = _coords(request)
    layout = _call(engine.corridor, codes)
    summaries = _call(engine.corridor_runs, codes, at)
    stats: dict = {}
    out = place_runs(summaries, table, layout, stats)
    _missing(response, [c.station for c in layout], table)
    response.headers["X-Geo-Skipped"] = str(stats["skipped_no_coords"])
    return out


@router.get("/track")
def track_route(request: Request, response: Response, engine: Engine, codes: Stations):
    table = _coords(request)
    layout = _call(engine.corridor, codes)       # same order/validation as /corridor
    order = [c.station for c in layout]
    _missing(response, order, table)
    return track(order, table)
