"""Lake writer: idempotent, atomic, hive-partitioned parquet.

Layout (relative to the lake root):
  events/{table}/service_date=YYYY-MM-DD/source={source}/part-0.parquet   (PARTITIONED tables)
  ref/{table}/source={source}/part-0.parquet                              (station, edge)
  quarantine/{table}/source={source}/ingested=YYYY-MM-DD/part-0.parquet

Partition columns (service_date, source) are NOT stored inside the event/ref files; they
live only in the path and the reader restores them with canonical dtypes. A write of a
given (table, source, service_date) fully replaces the previous file, so re-ingesting is
idempotent.
"""
from __future__ import annotations

import os
import re
from datetime import date
from pathlib import Path

import polars as pl

from tle.core.schema import PARTITIONED, TABLES, conform
from tle.ingest.base import EventBatch

PART_FILE = "part-0.parquet"
_SAFE = re.compile(r"^[A-Za-z0-9_.\-]+$")

# Natural keys used to dedupe within one write (last occurrence wins).
DEDUPE_KEYS: dict[str, list[str]] = {
    "observation": ["event_id"],
    "actual": ["run_id", "seq"],
    "schedule_rev": ["run_id", "seq"],
    "exception": ["run_id", "kind"],
    "station": ["code"],
    "edge": ["from_code", "to_code"],
}


def _check_name(value: str, what: str) -> str:
    if not value or not _SAFE.match(value):
        raise ValueError(f"invalid {what} {value!r}: must match {_SAFE.pattern}")
    return value


def table_dir(root: Path, table: str) -> Path:
    if table not in TABLES:
        raise KeyError(f"unknown table {table!r}")
    sub = "events" if table in PARTITIONED else "ref"
    return Path(root) / sub / table


def _atomic_write(df: pl.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    df.write_parquet(tmp)
    os.replace(tmp, path)


def _prepare(df: pl.DataFrame, table: str, source: str) -> pl.DataFrame:
    df = conform(df.drop("_reason", strict=False), table)
    bad = df.filter(pl.col("source").is_not_null() & (pl.col("source") != source))
    if bad.height:
        raise ValueError(
            f"{table}: {bad.height} rows have source != batch source {source!r} "
            f"(e.g. {bad['source'][0]!r})"
        )
    df = df.with_columns(pl.lit(source, dtype=pl.Utf8).alias("source"))
    keys = DEDUPE_KEYS.get(table)
    if keys:
        df = df.unique(subset=keys, keep="last", maintain_order=True)
    return df


def _merge_existing(path: Path, new: pl.DataFrame, table: str) -> pl.DataFrame:
    """Upsert: existing rows + new rows, deduped on the table's natural key (new wins)."""
    if not path.exists():
        return new
    old = pl.read_parquet(path).select(new.columns).cast(new.schema)
    keys = DEDUPE_KEYS.get(table)
    both = pl.concat([old, new], how="vertical")
    return both.unique(subset=keys, keep="last", maintain_order=True) if keys else both


def write_batch(batch: EventBatch, root: Path, *, mode: str = "merge") -> dict[str, int]:
    """Write every non-empty frame of `batch` into the lake. Returns rows in each touched file.

    mode="merge"   (default) upserts into existing partitions by natural key. Needed because
                   sources like pjay_live split one service_date across several files.
                   Re-writing the same rows is still idempotent.
    mode="replace" overwrites each touched (table, service_date, source) partition.
    """
    if mode not in ("merge", "replace"):
        raise ValueError(f"mode must be 'merge' or 'replace', got {mode!r}")
    root = Path(root)
    source = _check_name(batch.source, "source")
    written: dict[str, int] = {}
    for table, raw in batch.frames.items():
        if table not in TABLES:
            raise KeyError(f"unknown table {table!r}")
        if raw.height == 0:
            continue
        df = _prepare(raw, table, source)
        base = table_dir(root, table)
        if table in PARTITIONED:
            if df["service_date"].null_count():
                raise ValueError(f"{table}: rows with null service_date cannot be partitioned")
            n = 0
            parts = df.partition_by("service_date", as_dict=True, maintain_order=True)
            for (sd,), part in parts.items():
                path = base / f"service_date={sd.isoformat()}" / f"source={source}" / PART_FILE
                out = part.drop("service_date", "source")
                if mode == "merge":
                    out = _merge_existing(path, out, table)
                _atomic_write(out, path)
                n += out.height
        else:
            path = base / f"source={source}" / PART_FILE
            out = df.drop("source")
            if mode == "merge":
                out = _merge_existing(path, out, table)
            _atomic_write(out, path)
            n = out.height
        written[table] = n
    return written


def write_quarantine(df: pl.DataFrame, table: str, source: str, root: Path, ingested_on: date) -> int:
    """Write rejected rows (with a non-null `_reason` string column) for later inspection.

    Rows are stored as given (not conformed: quarantined rows are often malformed), so
    any `source` column inside the file is kept verbatim. The file for
    (table, source, ingested_on) is replaced on rewrite. Returns rows written.
    """
    if "_reason" not in df.columns:
        raise ValueError("quarantine frame must carry a `_reason` column")
    if table not in TABLES:
        raise KeyError(f"unknown table {table!r}")
    _check_name(source, "source")
    if df.height == 0:
        return 0
    df = df.with_columns(pl.col("_reason").cast(pl.Utf8))
    if df["_reason"].null_count():
        raise ValueError("quarantine `_reason` must be non-null for every row")
    path = (
        Path(root) / "quarantine" / table / f"source={source}"
        / f"ingested={ingested_on.isoformat()}" / PART_FILE
    )
    _atomic_write(df, path)
    return df.height
