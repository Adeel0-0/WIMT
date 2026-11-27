"""Place corridor runs on the map (card C31).

A `RunSummary.position` is a schematic offset in minutes along the corridor
(`engine.corridor()` offsets). The map position uses the SAME fraction between
`from_station` and `to_station`:

    f = (position - off[from]) / (off[to] - off[from])      clamped to [0, 1]
    lat/lon = from + f * (to - from)                         straight line (not track geometry)

Bearing is the initial great-circle bearing from `from_station` to `to_station`
(degrees clockwise from north, 0–360), i.e. the direction of travel. Positions stay
`position_inferred=True`: interpolated between reports, not GPS.

Edge cases:
  * `to_station` is None (standing at the last corridor stop) -> at `from_station`, no bearing.
  * `from_station` not on the corridor (train approaching: the engine sets position to the
    next station's offset) -> at `to_station`, bearing from `from_station` if it has coords.
  * a needed station has no coordinates -> the run is skipped and counted.
"""
from __future__ import annotations

import math
from collections.abc import Iterable, Mapping

from tle.geo.stations import CoordTable
from tle.serve.contract import CorridorStation, GeoRun, GeoStation, RunSummary


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float | None:
    """Initial great-circle bearing from point 1 to point 2, degrees in [0, 360)."""
    if lat1 == lat2 and lon1 == lon2:
        return None
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    x = math.sin(dl) * math.cos(p2)
    y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return round((math.degrees(math.atan2(x, y)) + 360.0) % 360.0, 1)


def fraction(position: float, off_from: float, off_to: float) -> float:
    span = off_to - off_from
    if span == 0:
        return 0.0
    return min(1.0, max(0.0, (position - off_from) / span))


def lerp(a: GeoStation, b: GeoStation, f: float) -> tuple[float, float]:
    return round(a.lat + f * (b.lat - a.lat), 6), round(a.lon + f * (b.lon - a.lon), 6)


def _coord(coords: CoordTable | Mapping[str, GeoStation], code: str | None) -> GeoStation | None:
    if code is None:
        return None
    return coords.get(code)


def _offsets(corridor: Iterable[CorridorStation] | Mapping[str, float]) -> dict[str, float]:
    if isinstance(corridor, Mapping):
        return dict(corridor)
    return {c.station: c.offset_min for c in corridor}


def place_runs(summaries: list[RunSummary], coords: CoordTable | Mapping[str, GeoStation],
               corridor: Iterable[CorridorStation] | Mapping[str, float],
               stats: dict | None = None) -> list[GeoRun]:
    """GeoRuns for `summaries`; runs whose stations lack coordinates are skipped.

    `stats` (optional dict) receives placed / skipped_no_coords / skipped_codes.
    """
    off = _offsets(corridor)
    out: list[GeoRun] = []
    skipped, missing = 0, set()
    for s in summaries:
        a, b = _coord(coords, s.from_station), _coord(coords, s.to_station)
        lat = lon = bear = None
        if s.to_station is None:                       # at the last corridor stop
            if a is not None:
                lat, lon = a.lat, a.lon
        elif s.from_station not in off:                # approaching the corridor
            if b is not None:
                lat, lon = b.lat, b.lon
                bear = bearing_deg(a.lat, a.lon, b.lat, b.lon) if a is not None else None
        elif a is not None and b is not None:
            f = fraction(s.position, off[s.from_station], off.get(s.to_station, off[s.from_station]))
            lat, lon = lerp(a, b, f)
            bear = bearing_deg(a.lat, a.lon, b.lat, b.lon)
        if lat is None:
            skipped += 1
            missing.update(c for c in (s.from_station, s.to_station) if c and _coord(coords, c) is None)
            continue
        out.append(GeoRun(**s.model_dump(), lat=lat, lon=lon, bearing_deg=bear))
    if stats is not None:
        stats.update(placed=len(out), skipped_no_coords=skipped, skipped_codes=sorted(missing))
    return out


def track(codes: list[str], coords: CoordTable | Mapping[str, GeoStation]) -> dict:
    """GeoJSON LineString through the stations in `codes` that have coordinates.

    Straight segments between consecutive stations — NOT the real track geometry.
    """
    pts = []
    for c in codes:
        g = _coord(coords, c.upper())
        if g is not None:
            pts.append([g.lon, g.lat])        # GeoJSON order is [lon, lat]
    return {"type": "LineString", "coordinates": pts}
