"""Station coordinates for the map (card C31).

Source: lake ref table `station` written by `tle ingest datameet` from datameet/railways
`stations.json` (CC0, ~2016 vintage; GeoJSON Point order is [lon, lat] — the adapter already
swaps it into `lat`/`lon` columns).

Cleaning, in order:
  1. rows without coordinates are dropped;
  2. coordinates outside India's bounding box are excluded (reason "outside_india_bbox");
  3. a station whose coordinates disagree with EVERY rail neighbour is excluded
     (reason "far_from_all_neighbours"): neighbours come from the observed network edges
     (lake `ref/network/edges.parquet`, consecutive stops in pjay_live schedules). The station
     is flagged when it has >= 2 neighbours with coordinates and is > `OUTLIER_KM` straight-line
     from all of them AND every such hop would need > `MAX_KMH` straight-line at the scheduled
     running time. Express trains skip stations, so distance alone is not enough;
  4. `tle/geo/overrides.json` aliases: a code that is missing from datameet but whose station
     exists there under another code borrows that code's coordinates. Aliases must be justified
     from the datameet file itself (same station name) — coordinates are never invented.

`load_coords(lake)` is cached per lake path; `geo_stations(codes)` returns the subset in
request order.
"""
from __future__ import annotations

import json
import math
import threading
from dataclasses import dataclass, field
from pathlib import Path

import polars as pl

from tle.serve.contract import GeoStation

# India (incl. Andaman & Nicobar / NE) generous bounding box.
LAT_MIN, LAT_MAX = 6.0, 37.5
LON_MIN, LON_MAX = 68.0, 97.5
OUTLIER_KM = 100.0
MAX_KMH = 160.0
EARTH_KM = 6371.0088
OVERRIDES = Path(__file__).with_name("overrides.json")


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_KM * math.asin(min(1.0, math.sqrt(a)))


def in_india(lat: float, lon: float) -> bool:
    return LAT_MIN <= lat <= LAT_MAX and LON_MIN <= lon <= LON_MAX


@dataclass
class CoordTable:
    """Clean coordinates keyed by station code, plus what was dropped and why."""
    coords: dict[str, GeoStation] = field(default_factory=dict)
    excluded: dict[str, str] = field(default_factory=dict)      # code -> reason
    aliases: dict[str, str] = field(default_factory=dict)       # code -> datameet code used
    stats: dict[str, int] = field(default_factory=dict)

    def get(self, code: str) -> GeoStation | None:
        return self.coords.get(code)

    def __contains__(self, code: str) -> bool:
        return code in self.coords

    def __len__(self) -> int:
        return len(self.coords)


def neighbour_outliers(coords: dict[str, tuple[float, float]],
                       edges: list[tuple[str, str, float | None]],
                       *, km: float = OUTLIER_KM, max_kmh: float = MAX_KMH) -> dict[str, str]:
    """Codes whose coordinates are implausible against every neighbour (see module doc).

    `edges` are (from, to, scheduled_minutes|None); direction is ignored.
    """
    nb: dict[str, dict[str, float | None]] = {}
    for a, b, m in edges:
        if a == b or a not in coords or b not in coords:
            continue
        for x, y in ((a, b), (b, a)):
            d = nb.setdefault(x, {})
            prev = d.get(y)
            d[y] = m if prev is None else (prev if m is None else min(prev, m))
    out: dict[str, str] = {}
    for code, ns in nb.items():
        if len(ns) < 2:
            continue
        la, lo = coords[code]
        bad = True
        for other, minutes in ns.items():
            dist = haversine_km(la, lo, *coords[other])
            fast = minutes is None or minutes <= 0 or dist / (minutes / 60.0) > max_kmh
            if dist <= km or not fast:
                bad = False
                break
        if bad:
            out[code] = "far_from_all_neighbours"
    return out


def corridor_outliers(codes: list[str], coords: dict[str, tuple[float, float]],
                      km: float = OUTLIER_KM) -> dict[str, str]:
    """Corridor check: a station > `km` from both of its corridor neighbours (with coords)."""
    have = [c for c in codes if c in coords]
    out = {}
    for i, c in enumerate(have):
        nbrs = [have[j] for j in (i - 1, i + 1) if 0 <= j < len(have)]
        if nbrs and all(haversine_km(*coords[c], *coords[n]) > km for n in nbrs) and len(nbrs) == 2:
            out[c] = "far_from_corridor_neighbours"
    return out


def build_table(stations: pl.DataFrame, edges: pl.DataFrame | None = None,
                overrides: dict | None = None) -> CoordTable:
    """Pure builder (tested directly): `stations` has code, name, lat, lon[, source]."""
    t = CoordTable()
    st = t.stats
    st["rows"] = stations.height
    raw: dict[str, tuple[float, float]] = {}
    names: dict[str, str | None] = {}
    for code, name, lat, lon in stations.select("code", "name", "lat", "lon").iter_rows():
        if code is None:
            continue
        code = str(code).strip().upper()
        if lat is None or lon is None or not (math.isfinite(lat) and math.isfinite(lon)):
            continue
        if code in raw:          # first row with coordinates wins (adapter already dedupes)
            continue
        if not in_india(lat, lon):
            t.excluded[code] = "outside_india_bbox"
            continue
        raw[code], names[code] = (float(lat), float(lon)), name
    st["with_coords"] = len(raw) + sum(1 for r in t.excluded.values() if r == "outside_india_bbox")
    if edges is not None and edges.height:
        cols = edges.columns
        m = "sched_run_min_med" if "sched_run_min_med" in cols else None
        rows = edges.select("from_station", "to_station", *( [m] if m else [] )).iter_rows()
        e = [(a, b, (r[0] if r else None)) for a, b, *r in rows]
        for code, why in neighbour_outliers(raw, e).items():
            t.excluded[code] = why
            raw.pop(code)
    for code, target in ((overrides or {}).get("aliases") or {}).items():
        code, target = code.upper(), str(target).upper()
        if code not in raw and target in raw:
            raw[code], names[code] = raw[target], names[target]
            t.aliases[code] = target
    t.coords = {c: GeoStation(station=c, name=names.get(c), lat=round(la, 6), lon=round(lo, 6))
                for c, (la, lo) in raw.items()}
    st["clean"] = len(t.coords)
    st["excluded"] = len(t.excluded)
    st["aliases"] = len(t.aliases)
    return t


def _read_overrides(path: Path = OVERRIDES) -> dict:
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _read_edges(lake: Path) -> pl.DataFrame | None:
    p = Path(lake) / "ref" / "network" / "edges.parquet"
    if not p.is_file():
        return None
    return pl.read_parquet(p, columns=["from_station", "to_station", "sched_run_min_med"])


_CACHE: dict[str, CoordTable] = {}
_LOCK = threading.Lock()


def load_coords(lake: Path | str = "data/lake", *, refresh: bool = False) -> CoordTable:
    """Clean coordinate table from the lake (cached per resolved lake path)."""
    from tle.lake import scan  # noqa: PLC0415 — keep import light for tests

    key = str(Path(lake).resolve())
    with _LOCK:
        if not refresh and key in _CACHE:
            return _CACHE[key]
        stations = scan(Path(lake), "station", sources=["datameet"]).collect()
        table = build_table(stations, _read_edges(Path(lake)), _read_overrides())
        _CACHE[key] = table
        return table


def geo_stations(codes: list[str], coords: CoordTable | None = None) -> list[GeoStation]:
    """GeoStations for `codes` (request order, duplicates removed); codes without coords skipped."""
    table = coords if coords is not None else load_coords()
    seen, out = set(), []
    for c in codes:
        c = c.upper()
        if c in seen:
            continue
        seen.add(c)
        g = table.get(c)
        if g is not None:
            out.append(g)
    return out
