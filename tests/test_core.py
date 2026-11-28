from datetime import UTC, date, datetime, timedelta

import polars as pl
import pytest

from tle.core import ids, schema, timeutil
from tle.core.clock import ReplayClock


def test_run_id_pads_train_number():
    assert ids.run_id("1595", date(2025, 2, 8)) == "01595:2025-02-08"
    assert ids.run_id(12728, "2026-11-24") == "12728:2026-11-24"


def test_event_id_expr_is_deterministic():
    df = pl.DataFrame({"a": ["x", "y"], "b": [None, "z"]})
    first = df.select(ids.event_id_expr("a", "b"))
    second = df.select(ids.event_id_expr("a", "b"))
    assert first.equals(second)
    assert first["event_id"].n_unique() == 2


def test_rollover_crosses_midnight():
    # 23:00, 23:50, 00:15, 01:10 IST on 24 Nov -> last two are 25 Nov IST
    out = timeutil.resolve_rollover(date(2026, 11, 24), [1380, 1430, 15, 70])
    ist = [timeutil.to_ist(t) for t in out]
    assert [t.day for t in ist] == [24, 24, 25, 25]


def test_rollover_keeps_small_backwards_step_for_validation():
    out = timeutil.resolve_rollover(date(2026, 11, 24), [600, 590])
    assert out[1] < out[0]  # same day; validation flags it


def test_ist_midnight_is_1830_utc_previous_day():
    assert timeutil.ist_midnight_utc(date(2026, 11, 24)) == datetime(2026, 11, 23, 18, 30, tzinfo=UTC)


def test_replay_clock_speed_seek_pause():
    t = [0.0]
    clk = ReplayClock(datetime(2026, 11, 24, 10, tzinfo=UTC), speed=60, _monotonic=lambda: t[0])
    t[0] = 1.0
    assert clk.now() == datetime(2026, 11, 24, 10, 1, tzinfo=UTC)
    clk.pause()
    t[0] = 5.0
    assert clk.now() == datetime(2026, 11, 24, 10, 1, tzinfo=UTC)
    clk.resume()
    t[0] = 6.0
    assert clk.now() == datetime(2026, 11, 24, 10, 2, tzinfo=UTC)
    clk.seek(datetime(2026, 11, 24, 15, tzinfo=UTC))
    assert clk.now() == datetime(2026, 11, 24, 15, tzinfo=UTC)


def test_replay_clock_created_paused_is_exactly_start():
    # A timer that moves on every read: pausing after construction would freeze at start + ε×speed.
    t = [0.0]

    def tick():
        t[0] += 0.001
        return t[0]

    start = datetime(2026, 11, 20, 6, 50, tzinfo=UTC)
    clk = ReplayClock(start, speed=60, paused=True, _monotonic=tick)
    assert clk.paused and clk.now() == start and clk.now() == start
    clk.resume()
    assert clk.now() > start


def test_replay_clock_rejects_naive_start():
    with pytest.raises(ValueError):
        ReplayClock(datetime(2026, 11, 24, 10))


def test_conform_fills_missing_and_rejects_unknown():
    df = pl.DataFrame({"code": ["BZA"], "lat": [16.5]})
    out = schema.conform(df, "station")
    assert out.columns == list(schema.STATION)
    assert out["name"].null_count() == 1
    with pytest.raises(ValueError):
        schema.conform(df.with_columns(pl.lit(1).alias("oops")), "station")
