"""Parquet lake: partitioned writes, canonical reads, quarantine and manifest."""
from tle.lake.manifest import read_manifest, update_manifest
from tle.lake.reader import duckdb_view, list_files, scan
from tle.lake.writer import write_batch, write_quarantine

__all__ = [
    "write_batch", "write_quarantine", "scan", "list_files", "duckdb_view",
    "update_manifest", "read_manifest",
]
