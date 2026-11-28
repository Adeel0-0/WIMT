"""tle.live.align: RailRadar route numbering -> NTES halt numbering (C39)."""
from __future__ import annotations

from datetime import UTC, date, datetime

import polars as pl

from tle.core.ids import run_id
from tle.ingest.base import EventBatch
from tle.lake.writer import write_batch
from tle.live.align import align_batch, borrow_ntes_schedule
from tle.live.contract import SOURCE

D = date(2026, 11, 28)
T = datetime(2026, 11, 28, 8, 0, tzinfo=UTC)


def _sched(rid, train, d, rows, source=SOURCE):
    return pl.DataFrame({
        "run_id": [rid] * len(rows), "train_no": [train] * len(rows), "service_date": [d] * len(rows),
        "seq": [r[0] for r in rows], "station": [r[1] for r in rows],
        "sched_arr": [T] * len(rows), "sched_dep": [T] * len(rows), "source": [source] * len(rows)})


def _obs(rid, d, seq, station, event="DEP"):
    return pl.DataFrame({
        "event_id": [f"{rid}|{seq}|{event}"], "source": [SOURCE], "run_id": [rid], "service_date": [d],
        "seq": [seq], "station": [station], "event": [event], "occurred_at": [T], "available_at": [T],
        "availability": ["measured"], "ingested_at": [T], "reported": [True], "quality": [1.0]})


def test_train_batch_renumbered_to_halt_order(tmp_path):
    rid = run_id("12806", D)
    b = EventBatch(SOURCE)
    b.put("schedule_rev", _sched(rid, "12806", D, [(1, "LPI"), (13, "SC"), (65, "BZA"), (123, "VSKP")]))
    b.put("observation", pl.concat([_obs(rid, D, 13, "SC"), _obs(rid, D, 65, "BZA", "ARR")]))
    out, st = align_batch(b, tmp_path / "lake")
    s = out.get("schedule_rev").sort("seq")
    assert s["seq"].to_list() == [1, 2, 3, 4] and s["station"].to_list() == ["LPI", "SC", "BZA", "VSKP"]
    assert s["stop_kind"].to_list() == ["origin", "passenger", "passenger", "terminus"]
    o = {r["station"]: r["seq"] for r in out.get("observation").to_dicts()}
    assert o == {"SC": 2, "BZA": 3} and st["dropped_obs"] == 0 and st["borrowed"] == 0


def test_board_obs_borrows_latest_ntes_timetable(tmp_path):
    lake = tmp_path / "lake"
    old = date(2026, 11, 26)
    hist = EventBatch("pjay_live")
    hist.put("schedule_rev", _sched(run_id("12806", old), "12806", old,
                                    [(1, "LPI"), (3, "SC"), (13, "BZA"), (25, "VSKP")], source="pjay_live"))
    write_batch(hist, lake)
    rid = run_id("12806", D)
    b = EventBatch(SOURCE)
    b.put("observation", _obs(rid, D, 65, "BZA", "ARR"))          # board: route seq 65
    out, st = align_batch(b, lake)
    assert st["borrowed"] == 1
    s = out.get("schedule_rev")
    assert set(s["run_id"]) == {rid} and set(s["source"]) == {SOURCE}
    assert s.sort("seq")["seq"].to_list() == [1, 3, 13, 25]       # NTES numbering kept as is
    assert (s["sched_arr"] - T).dt.total_days().unique().to_list() == [2]   # shifted 26 -> 28 Nov
    assert out.get("observation")["seq"].to_list() == [13]


def test_unplaceable_rows_are_dropped_not_guessed(tmp_path):
    rid = run_id("12806", D)
    b = EventBatch(SOURCE)
    b.put("observation", _obs(rid, D, 65, "BZA"))                  # no schedule anywhere
    out, st = align_batch(b, tmp_path / "lake")
    assert out.get("observation").height == 0
    assert st["dropped_obs"] == 1 and st["no_schedule_runs"] == 1


def test_borrow_returns_empty_without_history(tmp_path):
    assert borrow_ntes_schedule(tmp_path / "lake", "12806", D).is_empty()
