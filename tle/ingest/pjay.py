"""Adapter for the Hugging Face dataset `pjay-in/indian-railways-delays` (CC BY 4.0).

One input row = one stop of one run. Two variants:

* ``pjay_live``  (config ``2026-10-10_``): collected from NTES after each run ends. Each
  file ``data/YYYY/MM/<YYYY-MM-DD>.parquet`` holds runs that *finished* on that date and is
  published the next day, so every row becomes available at 00:00 IST of file_date + 1.
* ``pjay_2025``  (config ``2025-02-08_2026-02-07``): reconstructed archive
  (actual = scheduled + one delay per stop). No reported flags, no run_quality,
  status always "completed", availability unknown.

Timestamps in the source are ``timestamp[ms, tz=+05:30]``. Polars 2.x cannot parse a
fixed-offset time zone and panics on read, so ``load`` reads each file with PyArrow and
relabels tz-aware timestamps as UTC before handing them to Polars (metadata-only, since
Arrow stores UTC epochs). Thread-safe; no environment variables.
"""
from __future__ import annotations

import glob
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq

from tle.core.ids import event_id_expr, run_id_expr
from tle.core.schema import UTC_TS
from tle.ingest.base import EventBatch
from tle.ingest.labels import label_eligible_expr

Variant = Literal["pjay_live", "pjay_2025"]
VARIANTS: tuple[str, ...] = ("pjay_live", "pjay_2025")

_TS_COLS = ("scheduled_arrival", "scheduled_departure", "actual_arrival", "actual_departure")
_STR_COLS = ("train_number", "train_name", "category", "status", "station_code")
_FILE_COL = "_pjay_file"
_FILE_DATE_RE = r"(\d{4}-\d{2}-\d{2})\.parquet$"
_IST_OFFSET = timedelta(hours=5, minutes=30)


def _list_files(src: str) -> tuple[list[str], object | None]:
    """Expand a file / directory / glob / hf:// URL into parquet paths (+ fsspec fs if remote)."""
    if src.startswith("hf://"):
        from huggingface_hub import HfFileSystem

        fs = HfFileSystem()
        pattern = src if src.endswith(".parquet") or "*" in src else src.rstrip("/") + "/**/*.parquet"
        return sorted(fs.glob(pattern[len("hf://"):])), fs
    if os.path.isdir(src):
        return sorted(str(p) for p in Path(src).rglob("*.parquet")), None
    if any(ch in src for ch in "*?["):
        return sorted(glob.glob(src, recursive=True)), None
    return [src], None


def _utc_arrow(table: pa.Table) -> pa.Table:
    """Relabel tz-aware timestamps (e.g. '+05:30', which Polars can't parse) as UTC.

    Arrow stores tz-aware timestamps as UTC epoch, so this changes metadata only.
    """
    fields = [
        pa.field(f.name, pa.timestamp(f.type.unit, tz="UTC"))
        if pa.types.is_timestamp(f.type) and f.type.tz else f
        for f in table.schema
    ]
    return table.cast(pa.schema(fields))


def _read_arrow(src: str) -> pl.DataFrame:
    files, fs = _list_files(src)
    if not files:
        raise FileNotFoundError(f"no parquet files at {src!r}")
    frames = []
    for f in files:
        t = _utc_arrow(pq.read_table(f, filesystem=fs))
        frames.append(pl.from_arrow(t).with_columns(pl.lit(str(f)).alias(_FILE_COL)))
    return pl.concat(frames, how="diagonal_relaxed")


def _ts_to_utc(name: str, dtype: pl.DataType) -> pl.Expr:
    """Any datetime column -> Datetime(ms, UTC). Naive values are taken as IST."""
    c = pl.col(name)
    if isinstance(dtype, pl.Datetime):
        if dtype.time_zone is None:
            out = c.dt.replace_time_zone("Asia/Kolkata").dt.convert_time_zone("UTC")
        else:
            # Physical value is the UTC epoch regardless of the (possibly unparseable) tz.
            out = c.to_physical().cast(pl.Datetime(dtype.time_unit or "ms", "UTC"))
        return out.dt.cast_time_unit("ms").alias(name)
    if dtype == pl.Null:
        return pl.lit(None, dtype=UTC_TS).alias(name)
    # Strings (e.g. ISO with offset) as a fallback.
    return c.cast(pl.Utf8).str.to_datetime(time_unit="ms", time_zone="UTC", strict=False).alias(name)


def _clean_str(name: str) -> pl.Expr:
    s = pl.col(name).cast(pl.Utf8).str.strip_chars()
    return pl.when(s == "").then(None).otherwise(s).alias(name)


def _norm_train_no(col: str) -> pl.Expr:
    s = pl.col(col)
    return pl.when(s.str.contains(r"^\d+$")).then(s.str.zfill(5)).otherwise(s)


def _ist_midnight_after(file_date: pl.Expr) -> pl.Expr:
    """00:00 IST of (file_date + 1 day) as a UTC instant."""
    return (
        (file_date.cast(pl.Datetime("ms")) + timedelta(days=1) - _IST_OFFSET)
        .dt.replace_time_zone("UTC")
    )


def _to_utc_dt(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        raise ValueError("ingested_at / published_at must be timezone-aware")
    return dt.astimezone(timezone.utc)


class PjayAdapter:
    name = "pjay"

    def __init__(self, variant: Variant) -> None:
        if variant not in VARIANTS:
            raise ValueError(f"variant must be one of {VARIANTS}, got {variant!r}")
        self.variant: str = variant

    # ------------------------------------------------------------------ public API
    def load(
        self, path: str, *, ingested_at: datetime, published_at: datetime | None = None
    ) -> EventBatch:
        """Read a parquet file, directory, glob or hf:// URL into canonical frames."""
        lf = self._normalise(_read_arrow(str(path)).lazy())
        base = lf.with_columns(
            pl.col(_FILE_COL).str.extract(_FILE_DATE_RE, 1).str.to_date(strict=False).alias("_file_date")
        ).drop(_FILE_COL).collect()
        return self._build(base, ingested_at=ingested_at, published_at=published_at)

    def from_frame(
        self,
        df: pl.DataFrame,
        *,
        ingested_at: datetime,
        published_at: datetime | None = None,
        file_date: date | None = None,
    ) -> EventBatch:
        """Same mapping from an in-memory frame (raw pjay columns). For tests/notebooks."""
        base = self._normalise(df.lazy()).with_columns(
            pl.lit(file_date, dtype=pl.Date).alias("_file_date")
        ).collect()
        return self._build(base, ingested_at=ingested_at, published_at=published_at)

    # ------------------------------------------------------------------ internals
    def _normalise(self, lf: pl.LazyFrame) -> pl.LazyFrame:
        schema = lf.collect_schema()
        missing = [c for c in ("train_number", "start_date", "seq", "station_code") if c not in schema]
        if missing:
            raise ValueError(f"pjay input missing required columns {missing}")

        def opt(name: str, dtype: pl.DataType) -> pl.Expr:
            return pl.col(name) if name in schema else pl.lit(None, dtype=dtype).alias(name)

        exprs: list[pl.Expr] = []
        for c in _STR_COLS:
            exprs.append(_clean_str(c) if c in schema else pl.lit(None, dtype=pl.Utf8).alias(c))
        for c in _TS_COLS:
            exprs.append(_ts_to_utc(c, schema[c]) if c in schema else pl.lit(None, dtype=UTC_TS).alias(c))
        exprs += [
            pl.col("start_date").cast(pl.Date).alias("start_date"),
            pl.col("seq").cast(pl.Int16).alias("seq"),
            opt("arrival_reported", pl.Boolean).cast(pl.Boolean).alias("arrival_reported"),
            opt("departure_reported", pl.Boolean).cast(pl.Boolean).alias("departure_reported"),
            opt("arrival_delay_min", pl.Int32).cast(pl.Int32).alias("arrival_delay_min"),
            opt("departure_delay_min", pl.Int32).cast(pl.Int32).alias("departure_delay_min"),
            opt("run_quality", pl.Float32).cast(pl.Float32).alias("run_quality"),
        ]
        keep = [_FILE_COL] if _FILE_COL in schema else []
        return lf.select(*exprs, *keep).with_columns(
            pl.col("station_code").str.to_uppercase(),
            pl.col("status").str.to_lowercase().str.replace_all(r"[\s\-]+", "_").alias("status_kind"),
        )

    def _build(
        self, base: pl.DataFrame, *, ingested_at: datetime, published_at: datetime | None
    ) -> EventBatch:
        src = self.variant
        ingested = _to_utc_dt(ingested_at)
        live = src == "pjay_live"

        if live:
            if published_at is not None:
                avail = pl.lit(_to_utc_dt(published_at), dtype=UTC_TS)
            else:
                n_bad = base.select(pl.col("_file_date").is_null().sum()).item()
                if base.height and n_bad:
                    raise ValueError(
                        f"pjay_live: {n_bad} rows have no YYYY-MM-DD file date; pass published_at"
                    )
                avail = _ist_midnight_after(pl.col("_file_date"))
            availability = "published"
        else:
            avail = pl.lit(None, dtype=UTC_TS)
            availability = "unknown"

        b = base.with_columns(
            _norm_train_no("train_number").alias("train_no"),
            pl.col("start_date").alias("service_date"),
            pl.lit(src).alias("source"),
            avail.cast(UTC_TS).alias("available_at"),
        ).with_columns(run_id_expr("train_no", "service_date"))

        batch = EventBatch(source=src)

        # schedule_rev ---------------------------------------------------------
        min_seq = pl.col("seq").min().over("run_id")
        max_seq = pl.col("seq").max().over("run_id")
        stop_kind = (
            pl.when(pl.col("seq") == min_seq).then(pl.lit("origin"))
            .when((pl.col("seq") == max_seq) & pl.col("scheduled_departure").is_null())
            .then(pl.lit("terminus"))
            .otherwise(pl.lit("passenger"))
        )
        batch.put(
            "schedule_rev",
            b.select(
                "run_id", "train_no", "service_date", "seq",
                pl.col("station_code").alias("station"),
                pl.col("scheduled_arrival").alias("sched_arr"),
                pl.col("scheduled_departure").alias("sched_dep"),
                stop_kind.alias("stop_kind"),
                "train_name", "category", "source",
            ),
        )

        # observation ----------------------------------------------------------
        common = [
            "source", "run_id", "service_date", "seq",
            pl.col("station_code").alias("station"),
            "available_at",
            pl.lit(availability).alias("availability"),
            pl.lit(ingested, dtype=UTC_TS).alias("ingested_at"),
            pl.col("run_quality").alias("quality"),
        ]
        arr = b.filter(pl.col("actual_arrival").is_not_null()).select(
            *common,
            pl.lit("ARR").alias("event"),
            pl.col("actual_arrival").alias("occurred_at"),
            pl.col("arrival_reported").alias("reported"),
            pl.col("arrival_delay_min").alias("delay_min"),
        )
        dep = b.filter(pl.col("actual_departure").is_not_null()).select(
            *common,
            pl.lit("DEP").alias("event"),
            pl.col("actual_departure").alias("occurred_at"),
            pl.col("departure_reported").alias("reported"),
            pl.col("departure_delay_min").alias("delay_min"),
        )
        obs = pl.concat([arr, dep], how="vertical").with_columns(
            event_id_expr("source", "run_id", "seq", "event", "occurred_at")
        ).sort("run_id", "seq", "event")
        batch.put("observation", obs)

        # actual ---------------------------------------------------------------
        actual = b.select(
            "run_id", "service_date", "seq",
            pl.col("station_code").alias("station"),
            pl.col("actual_arrival").alias("act_arr"),
            pl.col("actual_departure").alias("act_dep"),
            pl.col("arrival_reported").alias("arr_reported"),
            pl.col("departure_reported").alias("dep_reported"),
            pl.col("arrival_delay_min").alias("arr_delay_min"),
            pl.col("departure_delay_min").alias("dep_delay_min"),
            "run_quality", "source",
            pl.col("available_at").alias("known_at"),
        ).with_columns(label_eligible_expr().alias("label_eligible"))
        batch.put("actual", actual)

        # exception ------------------------------------------------------------
        exc = (
            b.filter(pl.col("status_kind").is_not_null() & (pl.col("status_kind") != "completed"))
            .group_by("run_id", maintain_order=True)
            .agg(
                pl.col("service_date").first(),
                pl.col("status_kind").first().alias("kind"),
                pl.col("available_at").first(),
                pl.col("source").first(),
            )
        )
        batch.put("exception", exc)
        return batch
