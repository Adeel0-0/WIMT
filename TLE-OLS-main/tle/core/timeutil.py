"""Time helpers. Store UTC, render IST, and resolve HH:MM times that cross midnight."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import polars as pl

IST = timezone(timedelta(hours=5, minutes=30), "IST")
IST_NAME = "Asia/Kolkata"


def to_ist(dt: datetime) -> datetime:
    return dt.astimezone(IST)


def ist_midnight_utc(d: date) -> datetime:
    """00:00 IST on day d, as a UTC instant."""
    return datetime(d.year, d.month, d.day, tzinfo=IST).astimezone(timezone.utc)


def to_utc_expr(col: str) -> pl.Expr:
    """Any tz-aware or IST-naive datetime column -> UTC (ms)."""
    c = pl.col(col)
    return c.dt.convert_time_zone("UTC").dt.cast_time_unit("ms").alias(col)


def resolve_rollover(origin: date, clock_minutes: list[int | None]) -> list[datetime | None]:
    """Turn a run's sequence of IST clock times (minutes after midnight) into UTC instants.

    Times are in stop order. Whenever a time is earlier than the previous one by more
    than 6 hours we assume the run crossed midnight. A small backwards step (< 6 h)
    is kept on the same day so validation can flag it as a real data error.
    """
    out: list[datetime | None] = []
    day = 0
    prev: int | None = None
    base = ist_midnight_utc(origin)
    for m in clock_minutes:
        if m is None:
            out.append(None)
            continue
        if prev is not None and m < prev - 6 * 60:
            day += 1
        out.append(base + timedelta(days=day, minutes=m))
        prev = m
    return out
