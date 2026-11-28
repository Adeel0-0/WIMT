"""Canonical event tables (design §06). Every adapter must emit exactly these schemas.

All instants are UTC. `service_date` is the run's origin date (IST calendar day) and is
the lake partition key.
"""
from __future__ import annotations

import polars as pl

UTC_TS = pl.Datetime("ms", "UTC")

STOP_KINDS = ("origin", "passenger", "terminus")
EVENTS = ("ARR", "DEP", "PASS", "POS")
EXCEPTION_KINDS = ("cancelled", "partially_cancelled", "diverted", "rescheduled", "skipped", "incomplete")
# How we know when an observation became available:
#   measured  = provider gave a receipt/publish time per event
#   published = only the file/batch publish time is known (e.g. next-day dump)
#   unknown   = archive with no availability info; replay applies an assumed lag
AVAILABILITY = ("measured", "published", "unknown")

SCHEDULE_REV = {
    "run_id": pl.Utf8, "train_no": pl.Utf8, "service_date": pl.Date, "seq": pl.Int16,
    "station": pl.Utf8, "sched_arr": UTC_TS, "sched_dep": UTC_TS, "stop_kind": pl.Utf8,
    "train_name": pl.Utf8, "category": pl.Utf8, "source": pl.Utf8,
}

OBSERVATION = {
    "event_id": pl.Utf8, "source": pl.Utf8, "run_id": pl.Utf8, "service_date": pl.Date,
    "seq": pl.Int16, "station": pl.Utf8, "event": pl.Utf8,
    "occurred_at": UTC_TS, "available_at": UTC_TS, "availability": pl.Utf8,
    "ingested_at": UTC_TS, "reported": pl.Boolean, "quality": pl.Float32,
    "delay_min": pl.Int32, "platform": pl.Utf8, "lat": pl.Float64, "lon": pl.Float64,
}

ACTUAL = {
    "run_id": pl.Utf8, "service_date": pl.Date, "seq": pl.Int16, "station": pl.Utf8,
    "act_arr": UTC_TS, "act_dep": UTC_TS, "arr_reported": pl.Boolean, "dep_reported": pl.Boolean,
    "arr_delay_min": pl.Int32, "dep_delay_min": pl.Int32, "run_quality": pl.Float32,
    "label_eligible": pl.Boolean, "source": pl.Utf8, "known_at": UTC_TS,
}

EXCEPTION = {
    "run_id": pl.Utf8, "service_date": pl.Date, "kind": pl.Utf8,
    "from_seq": pl.Int16, "to_seq": pl.Int16, "available_at": UTC_TS, "source": pl.Utf8,
}

STATION = {
    "code": pl.Utf8, "name": pl.Utf8, "lat": pl.Float64, "lon": pl.Float64,
    "zone": pl.Utf8, "state": pl.Utf8, "source": pl.Utf8,
}

EDGE = {
    "from_code": pl.Utf8, "to_code": pl.Utf8, "km": pl.Float64, "n_trains": pl.Int32, "source": pl.Utf8,
}

TABLES: dict[str, dict] = {
    "schedule_rev": SCHEDULE_REV, "observation": OBSERVATION, "actual": ACTUAL,
    "exception": EXCEPTION, "station": STATION, "edge": EDGE,
}
# Tables partitioned by service_date; the rest are reference tables.
PARTITIONED = {"schedule_rev", "observation", "actual", "exception"}


def conform(df: pl.DataFrame, table: str) -> pl.DataFrame:
    """Select + cast to the canonical schema; missing columns become typed nulls."""
    schema = TABLES[table]
    extra = set(df.columns) - set(schema)
    if extra - {"_reason"}:
        raise ValueError(f"{table}: unexpected columns {sorted(extra)}")
    cols = [
        (pl.col(c).cast(t, strict=False) if c in df.columns else pl.lit(None, dtype=t)).alias(c)
        for c, t in schema.items()
    ]
    return df.select(cols)
