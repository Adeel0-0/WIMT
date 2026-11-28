"""Stable identifiers.

run_id   = "{train_no}:{origin_date}"   e.g. "12728:2026-11-24"
event_id = 16-hex hash of the fields that make an event unique, so re-ingesting the
           same source row always yields the same id (idempotent writes).
"""
from __future__ import annotations

import hashlib
from datetime import date

import polars as pl


def normalise_train_no(train_no: str | int) -> str:
    s = str(train_no).strip()
    return s.zfill(5) if s.isdigit() else s


def run_id(train_no: str | int, origin_date: date | str) -> str:
    d = origin_date if isinstance(origin_date, str) else origin_date.isoformat()
    return f"{normalise_train_no(train_no)}:{d}"


def event_id(*parts: object) -> str:
    raw = "|".join("" if p is None else str(p) for p in parts)
    return hashlib.blake2b(raw.encode(), digest_size=8).hexdigest()


def run_id_expr(train_col: str = "train_no", date_col: str = "origin_date") -> pl.Expr:
    return pl.concat_str(
        [pl.col(train_col), pl.col(date_col).cast(pl.Utf8)], separator=":"
    ).alias("run_id")


def event_id_expr(*cols: str, name: str = "event_id") -> pl.Expr:
    """Vectorised event id: the key fields joined with '|'.

    Deliberately not a Polars hash: `Expr.hash` is only stable within one Polars version,
    and a changed id would duplicate every event on re-ingest after an upgrade.
    `to_physical()` renders datetimes/dates as their integer epoch (canonical tables use ms),
    so the id doesn't depend on datetime string formatting either.
    """
    parts = [pl.col(c).to_physical().cast(pl.Utf8).fill_null("") for c in cols]
    return pl.concat_str(parts, separator="|").alias(name)
