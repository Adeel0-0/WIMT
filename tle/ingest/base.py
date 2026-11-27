"""Adapter contract (design §08). Every source converts into canonical tables.

An adapter is pure: given raw input (a file path, a DataFrame, an API page) it returns an
`EventBatch` of canonical DataFrames. It never writes to the lake itself; the lake
writer does that, so adapters stay unit-testable with tiny fixtures.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

import polars as pl

from tle.core.schema import TABLES, conform


@dataclass
class EventBatch:
    """Canonical frames produced by one adapter call. Missing tables are empty."""

    source: str
    frames: dict[str, pl.DataFrame] = field(default_factory=dict)

    def get(self, table: str) -> pl.DataFrame:
        if table in self.frames:
            return self.frames[table]
        return pl.DataFrame(schema=TABLES[table])

    def put(self, table: str, df: pl.DataFrame) -> None:
        self.frames[table] = conform(df, table)

    def counts(self) -> dict[str, int]:
        return {t: df.height for t, df in self.frames.items()}


class SourceAdapter(Protocol):
    name: str

    def load(self, path: str, *, ingested_at: datetime) -> EventBatch:
        """Read raw input at `path` (local path or hf:// URL) into canonical frames."""
        ...
