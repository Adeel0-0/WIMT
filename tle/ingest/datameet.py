"""datameet/railways adapter (CC0): station reference + station-to-station edges.

  stations.json   GeoJSON FeatureCollection; Point geometry [lon, lat] (may be null);
                  properties: state, code, name, zone, address
  trains.json     FeatureCollection of LineString routes (not used for edges; counted only)
  schedules.json  list of {arrival, day, train_name, station_name, station_code, id,
                  train_number, departure}

Emits `station` (dedupe by code, first feature with coordinates wins) and `edge`
(consecutive stops per train ordered by `id`; km null; n_trains = distinct trains using the
directed pair). Missing files are tolerated and recorded in `self.stats`.
The data is ~2016 vintage: codes may differ from current ones.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import polars as pl

from tle.ingest.base import EventBatch

SOURCE = "datameet"


def _read_json(path: Path):
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8", errors="replace"))


def _s(v) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def _f(v) -> float | None:
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def _features(doc) -> list[dict]:
    if isinstance(doc, dict):
        return [f for f in doc.get("features") or [] if isinstance(f, dict)]
    if isinstance(doc, list):
        return [f for f in doc if isinstance(f, dict)]
    return []


class DatameetAdapter:
    name = SOURCE

    def __init__(self) -> None:
        self.stats: dict[str, int] = {}

    def load(self, directory: str, *, ingested_at: datetime) -> EventBatch:
        st: dict[str, int] = {}
        self.stats = st
        root = Path(directory)
        stations = _read_json(root / "stations.json")
        trains = _read_json(root / "trains.json")
        schedules = _read_json(root / "schedules.json")
        for name, doc in (("stations", stations), ("trains", trains), ("schedules", schedules)):
            st[f"{name}_file_missing"] = int(doc is None)
        st["train_features"] = len(_features(trains))

        batch = EventBatch(SOURCE)
        sched = self._schedules(schedules, st)
        batch.put("station", self._stations(stations, sched, st))
        batch.put("edge", self._edges(sched, st))
        return batch

    # ------------------------------------------------------------------ stations

    def _stations(self, doc, sched: pl.DataFrame, st: dict) -> pl.DataFrame:
        rows = []
        bad_geom = 0
        for f in _features(doc):
            p = f.get("properties") or {}
            code = _s(p.get("code"))
            if code is None:
                continue
            lon = lat = None
            g = f.get("geometry")
            if isinstance(g, dict) and g.get("type") == "Point":
                c = g.get("coordinates")
                if isinstance(c, (list, tuple)) and len(c) >= 2:
                    lon, lat = _f(c[0]), _f(c[1])  # GeoJSON order is [lon, lat]
            if lon is not None and lat is not None and not (-180 <= lon <= 180 and -90 <= lat <= 90):
                lon = lat = None
            if lon is None or lat is None:
                lon = lat = None
                bad_geom += 1
            rows.append({
                "code": code.upper(), "name": _s(p.get("name")), "lat": lat, "lon": lon,
                "zone": _s(p.get("zone")), "state": _s(p.get("state")),
            })
        st["station_features"] = len(rows)
        st["station_null_geometry"] = bad_geom
        schema = {"code": pl.Utf8, "name": pl.Utf8, "lat": pl.Float64, "lon": pl.Float64,
                  "zone": pl.Utf8, "state": pl.Utf8}
        s = pl.DataFrame(rows, schema=schema, orient="row") if rows else pl.DataFrame(schema=schema)
        s = s.with_row_index("_i")
        # dedupe: prefer a feature with coordinates, then file order
        s = s.sort(pl.col("lat").is_null(), "_i").unique("code", keep="first", maintain_order=True).sort("_i").drop("_i")
        st["station_duplicates_dropped"] = len(rows) - s.height
        # stations only seen in schedules: add name-only rows
        extra = (
            sched.filter(pl.col("station_code").is_not_null())
            .group_by("station_code", maintain_order=True).agg(pl.col("station_name").drop_nulls().first())
            .rename({"station_code": "code", "station_name": "name"})
            .join(s.select("code"), on="code", how="anti")
        )
        st["stations_from_schedules_only"] = extra.height
        return pl.concat([s, extra], how="diagonal_relaxed").with_columns(pl.lit(SOURCE).alias("source"))

    # ------------------------------------------------------------------ schedules / edges

    def _schedules(self, doc, st: dict) -> pl.DataFrame:
        rows = []
        for r in doc if isinstance(doc, list) else []:
            if not isinstance(r, dict):
                continue
            code = _s(r.get("station_code"))
            rows.append({
                "train_number": _s(r.get("train_number")),
                "station_code": code.upper() if code else None,
                "station_name": _s(r.get("station_name")),
                "id": _f(r.get("id")),
            })
        st["schedule_rows"] = len(rows)
        schema = {"train_number": pl.Utf8, "station_code": pl.Utf8, "station_name": pl.Utf8, "id": pl.Float64}
        return pl.DataFrame(rows, schema=schema, orient="row") if rows else pl.DataFrame(schema=schema)

    def _edges(self, sched: pl.DataFrame, st: dict) -> pl.DataFrame:
        s = (
            sched.filter(pl.col("train_number").is_not_null() & pl.col("station_code").is_not_null())
            .with_row_index("_i")
            .sort("train_number", "id", "_i", nulls_last=True)
            .with_columns(pl.col("station_code").shift(-1).over("train_number").alias("to_code"))
            .rename({"station_code": "from_code"})
            .filter(pl.col("to_code").is_not_null() & (pl.col("from_code") != pl.col("to_code")))
        )
        e = s.group_by("from_code", "to_code").agg(pl.col("train_number").n_unique().cast(pl.Int32).alias("n_trains"))
        e = e.sort("from_code", "to_code").with_columns(
            pl.lit(None, pl.Float64).alias("km"), pl.lit(SOURCE).alias("source"))
        st["edges"] = e.height
        return e
