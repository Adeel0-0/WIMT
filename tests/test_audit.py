from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import polars as pl
import pytest

from tle.core.schema import conform
from tle.ingest.base import EventBatch
from tle.audit import build_audit, render_markdown, write_report
from tle.ingest.validate import validate

# helpers mirrored from test_validate (kept local so test files stay independent)
D = date(2026, 11, 24)
T0 = datetime(2026, 11, 24, 0, 0, tzinfo=timezone.utc)
RUN = "12728:2026-11-24"


def t(minutes: int | None) -> datetime | None:
    return None if minutes is None else T0 + timedelta(minutes=minutes)


def sched(rows: list[tuple], run: str = RUN) -> pl.DataFrame:
    """rows: (seq, station, arr_min, dep_min)"""
    return conform(pl.DataFrame({
        "run_id": [run] * len(rows), "train_no": [run.split(":")[0]] * len(rows),
        "service_date": [D] * len(rows), "seq": [r[0] for r in rows], "station": [r[1] for r in rows],
        "sched_arr": [t(r[2]) for r in rows], "sched_dep": [t(r[3]) for r in rows],
    }, schema_overrides={"sched_arr": pl.Datetime("ms", "UTC"), "sched_dep": pl.Datetime("ms", "UTC")}),
        "schedule_rev")


def obs(rows: list[tuple], run: str = RUN) -> pl.DataFrame:
    """rows: (event_id, seq, event, occurred_min, delay_min)"""
    return conform(pl.DataFrame({
        "event_id": [r[0] for r in rows], "run_id": [run] * len(rows), "service_date": [D] * len(rows),
        "seq": [r[1] for r in rows], "station": ["X"] * len(rows), "event": [r[2] for r in rows],
        "occurred_at": [t(r[3]) for r in rows], "delay_min": [r[4] for r in rows],
    }, schema_overrides={"occurred_at": pl.Datetime("ms", "UTC"), "delay_min": pl.Int32}), "observation")


GOOD_SCHED = [(1, "A", None, 0), (2, "B", 60, 65), (3, "C", 120, None)]
GOOD_OBS = [("e1", 1, "DEP", 5, 5), ("e2", 2, "ARR", 70, 10), ("e3", 2, "DEP", 75, 10), ("e4", 3, "ARR", 130, 10)]


def batch(**frames) -> EventBatch:
    b = EventBatch(source="test")
    for k, v in frames.items():
        b.put(k, v)
    return b


OTHER = "11111:2026-11-24"
EXC_RUN = "33333:2026-11-25"


def known_batch():
    s = sched(GOOD_SCHED).vstack(sched(GOOD_SCHED, run=OTHER))
    o = obs([("e1", 1, "DEP", 5, 5), ("e2", 2, "ARR", 70, 10), ("e3", 2, "DEP", 75, 10),
             ("e4", 3, "ARR", 130, 20),            # mismatch: implied 10, says 20
             ("bad", 3, "DEP", None, 5000)])       # missing_time;delay_out_of_range
    a = conform(pl.DataFrame({
        "run_id": [RUN] * 4, "service_date": [D] * 4, "seq": [1, 2, 3, 2],
        "act_arr": [None, t(70), t(130), t(71)], "act_dep": [t(5), t(75), None, None],
        "arr_reported": [None, True, False, True], "label_eligible": [False, True, True, True],
        "arr_delay_min": [None, 10, 20, 11],
    }, schema_overrides={"act_arr": pl.Datetime("ms", "UTC"), "act_dep": pl.Datetime("ms", "UTC"),
                         "arr_reported": pl.Boolean, "arr_delay_min": pl.Int32}), "actual")
    e = conform(pl.DataFrame({"run_id": [EXC_RUN], "service_date": [date(2026, 11, 25)],
                              "kind": ["diverted"]}), "exception")
    return batch(schedule_rev=s, observation=o, actual=a, exception=e)


@pytest.fixture
def audit():
    return build_audit(validate(known_batch()), min_station_stops=2)


def test_counts(audit):
    assert audit["rows"] == {
        "actual": {"clean": 3, "quarantined": 1},
        "exception": {"clean": 1, "quarantined": 0},
        "observation": {"clean": 4, "quarantined": 1},
        "schedule_rev": {"clean": 6, "quarantined": 0},
    }
    assert audit["n_runs"] == 3
    assert audit["n_trains"] == 3
    assert audit["service_date_min"] == "2026-11-24"
    assert audit["service_date_max"] == "2026-11-25"
    assert audit["exceptions_by_kind"] == {"diverted": 1}
    assert audit["quarantine_reasons"] == {
        "observation": {"delay_out_of_range": 1, "missing_time": 1},
        "actual": {"duplicate": 1},
    }
    assert audit["run_flags"] == {"delay_mismatch": 1, "no_actuals": 1}
    assert audit["obs_per_run_median"] == 0.0  # runs: 4, 0, 0 observations


def test_label_quality(audit):
    lq = audit["label_quality"]
    assert lq["n_actual"] == 3
    assert lq["arr_reported_true"] == pytest.approx(1 / 3)
    assert lq["arr_reported_false"] == pytest.approx(1 / 3)
    assert lq["arr_reported_null"] == pytest.approx(1 / 3)
    assert lq["label_eligible"] == pytest.approx(2 / 3)
    p = lq["arr_delay_percentiles"]  # eligible delays [10, 20], linear interpolation
    assert p == pytest.approx({"p10": 11.0, "p50": 15.0, "p90": 19.0, "p99": 19.9})


def test_missing_stations_and_mismatch(audit):
    top = audit["top_missing_stations"]
    assert [s["station"] for s in top] == ["A", "B", "C"]
    assert all(s["scheduled"] == 2 and s["missing"] == 1 and s["rate"] == 0.5 for s in top)
    mm = audit["mismatch"]
    assert (mm["comparable_obs"], mm["mismatched_obs"]) == (4, 1)
    assert mm["obs_rate"] == pytest.approx(0.25)
    assert mm["run_rate"] == pytest.approx(1 / 3)
    # threshold filter: no station has >= 20 scheduled stops here
    assert build_audit(validate(known_batch()))["top_missing_stations"] == []


def test_empty_batch_does_not_crash():
    a = build_audit(validate(batch()))
    assert a["n_runs"] == 0
    assert a["label_quality"]["arr_reported_true"] is None
    assert "# Empty" in render_markdown(a, "Empty")


def test_markdown_and_write(audit, tmp_path):
    md = render_markdown(audit, "Audit test")
    assert md.startswith("# Audit test")
    for h in ("## Overview", "## Rows per table", "## Quarantine reasons", "## Run flags",
              "## Exceptions", "## Label quality", "## Delay mismatch", "## Stations by missing-actual rate"):
        assert h in md
    assert "| delay_mismatch | 1 |" in md
    p = write_report(audit, tmp_path / "sub" / "audit.md")
    assert p.read_text(encoding="utf-8") == render_markdown(audit, "Data audit")
