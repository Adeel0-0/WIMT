"""C36: LiveEngine + live API mode on a tmp lake (source railradar_live, no network)."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import polars as pl
import pytest
from fastapi.testclient import TestClient

from tests.test_serve_engine import write_model
from tle.api.app import create_app, load_engine
from tle.features.hist import fit_hist
from tle.ingest.base import EventBatch
from tle.lake import write_batch
from tle.live.contract import CALIBRATION_NOTE, ENV_KEY, SOURCE
from tle.serve.fake import FakeEngine
from tle.serve.live import FUTURE_SLACK, LiveEngine, ist_days
from tle.serve.state import LakeState

UTC = timezone.utc
TODAY, YDAY = date(2026, 11, 28), date(2026, 11, 27)
NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)          # 17:30 IST
STATIONS = ["S1", "S2", "S3", "S4"]


def t(d: date, hh: int, mm: int) -> datetime:
    return datetime(d.year, d.month, d.day, hh, mm, tzinfo=UTC)


class FakeClock:
    def __init__(self, now: datetime):
        self.t = now

    def now(self) -> datetime:
        return self.t


def _stops(d: date):
    return [("S1", None, t(d, 10, 0)), ("S2", t(d, 10, 30), t(d, 10, 32)),
            ("S3", t(d, 11, 0), t(d, 11, 2)), ("S4", t(d, 11, 30), None)]


def _obs_row(rid, d, seq, ev, occ, delay, avail, k):
    return dict(event_id=f"{rid}|{seq}|{ev}|{k}", run_id=rid, service_date=d, seq=seq,
                station=STATIONS[seq - 1], event=ev, occurred_at=occ, available_at=avail,
                availability="measured", ingested_at=avail, reported=True, delay_min=delay)


def write_lake(root: Path, *, with_late_obs: bool = True) -> Path:
    """Run 100 today: S1 DEP 10:05 (available at once), S2 ARR 10:40 whose RailRadar
    lastUpdatedAt is 11:00 (later than occurred_at + LAG). Run 200 yesterday, complete,
    with label-eligible actuals so the history priors can be fitted."""
    b = EventBatch(SOURCE)
    sched, obs, act = [], [], []
    for train, d in (("100", TODAY), ("200", YDAY)):
        rid = f"{train}:{d.isoformat()}"
        for i, (stn, sa, sd) in enumerate(_stops(d), start=1):
            sched.append(dict(run_id=rid, train_no=train, service_date=d, seq=i, station=stn,
                              sched_arr=sa, sched_dep=sd, category="EXP"))
    r1 = f"100:{TODAY.isoformat()}"
    obs.append(_obs_row(r1, TODAY, 1, "DEP", t(TODAY, 10, 5), 5, t(TODAY, 10, 5), 0))
    if with_late_obs:
        obs.append(_obs_row(r1, TODAY, 2, "ARR", t(TODAY, 10, 40), 10, t(TODAY, 11, 0), 1))
    r2 = f"200:{YDAY.isoformat()}"
    for k, (seq, ev, occ, dl) in enumerate([(1, "DEP", t(YDAY, 10, 3), 3), (2, "ARR", t(YDAY, 10, 38), 8),
                                            (2, "DEP", t(YDAY, 10, 41), 9), (3, "DEP", t(YDAY, 11, 12), 10),
                                            (4, "ARR", t(YDAY, 11, 42), 12)]):
        obs.append(_obs_row(r2, YDAY, seq, ev, occ, dl, occ + timedelta(minutes=1), k))
    for seq, (aa, dl) in {2: (t(YDAY, 10, 38), 8), 3: (t(YDAY, 11, 10), 10), 4: (t(YDAY, 11, 42), 12)}.items():
        act.append(dict(run_id=r2, service_date=YDAY, seq=seq, station=STATIONS[seq - 1], act_arr=aa,
                        arr_delay_min=dl, arr_reported=True, label_eligible=True))
    b.put("schedule_rev", pl.DataFrame(sched))
    b.put("observation", pl.DataFrame(obs))
    b.put("actual", pl.DataFrame(act))
    write_batch(b, root)
    return root


def add_obs(lake: Path, rows: list[dict]) -> None:
    b = EventBatch(SOURCE)
    b.put("observation", pl.DataFrame(rows))
    write_batch(b, lake)


@pytest.fixture(scope="module")
def assets(tmp_path_factory):
    root = tmp_path_factory.mktemp("live")
    lake = write_lake(root / "lake")
    hist = root / "hist"
    fit_hist(lake, SOURCE, (YDAY, TODAY)).save(hist)
    md = write_model(root / "model")
    return {"root": root, "lake": lake, "hist": hist, "md": md}


def make_engine(assets, lake: Path, clock: FakeClock) -> LiveEngine:
    return LiveEngine(lake, model_dir=assets["md"], clock=clock, hist_dir=assets["hist"],
                      ledger_root=assets["root"] / "out")


@pytest.fixture
def eng(assets, tmp_path):
    lake = write_lake(tmp_path / "lake")
    return make_engine(assets, lake, FakeClock(NOW))


# ------------------------------------------------------------------------------- engine
def test_live_point_in_time_uses_available_at(eng):
    rid = f"100:{TODAY.isoformat()}"
    rv = eng.run_view(rid, t(TODAY, 10, 50))         # S2 ARR occurred 10:40 but only published 11:00
    assert rv.evidence.station == "S1" and rv.evidence.event == "DEP"
    assert rv.stops[1].actual_arr is None
    rv = eng.run_view(rid, t(TODAY, 11, 0))
    assert rv.evidence.station == "S2" and rv.evidence.event == "ARR"
    assert rv.stops[1].actual_arr == t(TODAY, 10, 40)
    assert eng.run_view(rid, t(TODAY, 10, 6)).status == "not_started"    # LAG still applies
    # history: no forecast was issued from the S2 report before it was available
    hist = eng.stop_history(rid, 3, t(TODAY, 11, 5))
    assert hist and min(f.issued_at for f in hist) >= t(TODAY, 10, 7)
    assert not any(t(TODAY, 10, 42) <= f.issued_at < t(TODAY, 11, 0) and "S2" in " ".join(f.reasons)
                   for f in hist)


def test_state_default_rule_unchanged(eng):
    """Without the option LakeState keeps occurred_at + LAG (replay behaviour)."""
    old = LakeState(eng.lake, SOURCE, (YDAY, TODAY))
    live = eng.state
    rid = f"100:{TODAY.isoformat()}"
    at_ms = int(t(TODAY, 10, 50).timestamp() * 1000)
    assert old.ev_value(old.evidence_index(rid, at_ms), "station") == "S2"
    assert live.ev_value(live.evidence_index(rid, at_ms), "station") == "S1"


def test_refresh_picks_up_new_observations(eng):
    rid = f"100:{TODAY.isoformat()}"
    assert eng.refresh() is False                         # nothing changed
    assert eng.run_view(rid, t(TODAY, 11, 30)).evidence.event == "ARR"
    gen = eng.generation
    add_obs(eng.lake, [_obs_row(rid, TODAY, 2, "DEP", t(TODAY, 10, 44), 12, t(TODAY, 10, 46), 9)])
    assert eng.refresh() is True and eng.generation == gen + 1
    rv = eng.run_view(rid, t(TODAY, 11, 30))
    assert rv.evidence.event == "DEP" and rv.evidence.station == "S2" and rv.evidence.delay_min == 12


def test_background_refresh_thread(eng):
    rid = f"100:{TODAY.isoformat()}"
    add_obs(eng.lake, [_obs_row(rid, TODAY, 3, "DEP", t(TODAY, 11, 15), 13, t(TODAY, 11, 16), 7)])
    eng.start_refresh(0.05)
    try:
        import time
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and eng.run_view(rid, t(TODAY, 11, 30)).evidence.station != "S3":
            time.sleep(0.05)
    finally:
        eng.stop_refresh()
    assert eng.run_view(rid, t(TODAY, 11, 30)).evidence.station == "S3"


def test_future_at_is_clamped_to_now(eng):
    rid = f"100:{TODAY.isoformat()}"
    assert eng.run_view(rid, NOW + timedelta(hours=2)).as_of == NOW
    near = NOW + FUTURE_SLACK - timedelta(minutes=1)
    assert eng.run_view(rid, near).as_of == near


def test_replay_info_live_window(eng):
    info = eng.replay_info()
    assert (info.first_day, info.last_day) == (YDAY, TODAY)
    assert info.default_start == NOW
    assert eng.mode == "live"


def test_ist_midnight_rollover(assets, tmp_path):
    assert ist_days(datetime(2026, 11, 28, 18, 29, tzinfo=UTC)) == (YDAY, TODAY)    # 23:59 IST
    assert ist_days(datetime(2026, 11, 28, 18, 30, tzinfo=UTC)) == (TODAY, date(2026, 11, 29))
    clock = FakeClock(datetime(2026, 11, 28, 18, 29, tzinfo=UTC))
    eng = make_engine(assets, write_lake(tmp_path / "lake"), clock)
    assert eng.days == (YDAY, TODAY) and f"200:{YDAY.isoformat()}" in eng.state.runs
    clock.t = datetime(2026, 11, 28, 18, 31, tzinfo=UTC)
    assert eng.refresh() is True
    assert eng.days == (TODAY, date(2026, 11, 29))
    assert f"200:{YDAY.isoformat()}" not in eng.state.runs and f"100:{TODAY.isoformat()}" in eng.state.runs
    assert eng.replay_info().last_day == date(2026, 11, 29)


def test_empty_lake_boots(assets, tmp_path):
    eng = make_engine(assets, tmp_path / "empty", FakeClock(NOW))
    assert eng.corridor_runs(STATIONS, NOW) == []
    assert eng.find_run("100", TODAY) is None
    assert eng.replay_info().first_day == YDAY
    assert eng.refresh() is False
    write_lake(tmp_path / "empty")                         # data arrives later: picked up
    assert eng.refresh() is True and eng.find_run("100", TODAY) == f"100:{TODAY.isoformat()}"


# ------------------------------------------------------------------------------- API
@pytest.fixture
def live_client(eng, monkeypatch):
    monkeypatch.delenv(ENV_KEY, raising=False)
    monkeypatch.delenv("TLE_REPLAY_URL", raising=False)
    app = create_app(eng, tick_s=0.02, heartbeat_s=0.05, live_refresh=False)
    app.state.sessions.now_fn = eng.now
    with TestClient(app) as c:
        yield c


def test_mode_live(live_client, monkeypatch):
    m = live_client.get("/api/v1/mode").json()
    assert m["mode"] == "live" and m["source"] == SOURCE and m["key_configured"] is False
    assert m["calibration_note"] == CALIBRATION_NOTE and m["budget"] is None and m["replay_url"] is None
    assert datetime.fromisoformat(m["now"]) == NOW
    monkeypatch.setenv(ENV_KEY, "secret-value-xyz")
    monkeypatch.setenv("TLE_REPLAY_URL", "http://127.0.0.1:8010")
    r = live_client.get("/api/v1/mode")
    assert r.json()["key_configured"] is True and r.json()["replay_url"] == "http://127.0.0.1:8010"
    assert "secret-value-xyz" not in r.text
    assert live_client.get("/readyz").json()["mode"] == "live"
    info = live_client.get("/api/v1/replay/info").json()
    assert (info["first_day"], info["last_day"]) == (str(YDAY), str(TODAY))


def test_mode_replay(monkeypatch):
    monkeypatch.delenv(ENV_KEY, raising=False)
    monkeypatch.setenv("TLE_REPLAY_URL", "http://replay.example")
    with TestClient(create_app(FakeEngine())) as c:
        m = c.get("/api/v1/mode").json()
    assert m["mode"] == "replay" and m["budget"] is None and m["calibration_note"] is None
    assert m["replay_url"] == "http://replay.example" and m["key_configured"] is False


def test_live_fetch_without_collector(live_client, monkeypatch):
    r = live_client.post("/api/v1/live/fetch", json={"train_no": "12704"})
    assert r.status_code == 200 and r.json() == {"run_id": None, "fetched": False, "reason": "no_key"}
    monkeypatch.setenv(ENV_KEY, "k")
    assert live_client.post("/api/v1/live/fetch", json={"train_no": "12704"}).json()["reason"] == "error"
    assert live_client.post("/api/v1/live/fetch", json={}).status_code == 422


def test_live_fetch_with_collector(live_client, eng):
    rid = f"100:{TODAY.isoformat()}"
    calls = []

    class Coll:
        def fetch_train(self, train_no):
            calls.append(train_no)
            add_obs(eng.lake, [_obs_row(rid, TODAY, 4, "ARR", t(TODAY, 11, 50), 20, t(TODAY, 11, 51), 8)])
            return {"run_id": rid, "fetched": True, "reason": "ok"}

    live_client.app.state.collector = Coll()
    r = live_client.post("/api/v1/live/fetch", json={"train_no": "100"}).json()
    assert r == {"run_id": rid, "fetched": True, "reason": "ok"} and calls == ["100"]
    assert eng.run_view(rid, NOW).status == "completed"          # refreshed right away

    class Broken:
        def fetch_train(self, train_no):
            raise RuntimeError("boom")

    live_client.app.state.collector = Broken()
    assert live_client.post("/api/v1/live/fetch", json={"train_no": "100"}).json()["reason"] == "error"


def test_live_sessions_reject_seek_pause_speed(live_client):
    s = live_client.post("/api/v1/replay/sessions", json={"start": "2026-11-20T06:00:00Z", "speed": 60})
    assert s.status_code == 201
    info = s.json()
    assert info["speed"] == 1 and info["paused"] is False and datetime.fromisoformat(info["at"]) == NOW
    sid = info["session_id"]
    for body in ({"at": "2026-11-28T09:00:00Z"}, {"paused": True}, {"speed": 60}):
        r = live_client.patch(f"/api/v1/replay/sessions/{sid}", json=body)
        assert r.status_code == 409, body
        assert "live session" in r.json()["detail"]
    assert live_client.patch(f"/api/v1/replay/sessions/{sid}", json={"paused": False}).status_code == 200
    assert live_client.patch(f"/api/v1/replay/sessions/{sid}", json={"speed": 1}).status_code == 200
    runs = live_client.get("/api/v1/corridor/runs", params={"session": sid, "stations": ",".join(STATIONS)})
    assert runs.status_code == 200


def test_replay_sessions_still_seek_with_replay_engine():
    with TestClient(create_app(FakeEngine())) as c:
        sid = c.post("/api/v1/replay/sessions", json={"speed": 60}).json()["session_id"]
        r = c.patch(f"/api/v1/replay/sessions/{sid}", json={"at": "2026-11-20T07:30:00Z", "paused": True})
        assert r.status_code == 200 and r.json()["paused"] is True


def test_load_engine_live_never_crashes(monkeypatch, tmp_path):
    monkeypatch.setenv("TLE_ENGINE", "live")
    monkeypatch.setenv("TLE_LAKE", str(tmp_path / "nope"))
    e = load_engine()
    assert e is not None and hasattr(e, "corridor_runs")


# ------------------------------------------------------------------------------- live + replay
@pytest.fixture
def both_client(eng, monkeypatch):
    """One app: live at "/", replay (sharing the live engine's model) mounted at /replay."""
    monkeypatch.delenv("TLE_REPLAY_URL", raising=False)
    rep = eng.replay_engine(source=SOURCE, days=(YDAY, TODAY))
    app = create_app(eng, replay_engine=rep, tick_s=0.02, heartbeat_s=0.05, live_refresh=False)
    app.state.sessions.now_fn = eng.now
    with TestClient(app) as c:
        yield c


def test_both_mode_and_shared_model(both_client, eng):
    live = both_client.get("/api/v1/mode").json()
    rep = both_client.get("/replay/api/v1/mode").json()
    assert live["mode"] == "live" and live["replay_url"] == "/replay/"
    assert rep["mode"] == "replay" and rep["calibration_note"] is None
    assert rep["live_url"] == "/" and live["live_url"] is None          # replay links back to live
    sub = both_client.app.state.replay_app.state.engine
    assert sub.issuer is eng._base.issuer and sub.ledger is eng._base.ledger      # loaded once
    assert sub.state is not eng.state and sub.at_max > eng.now()
    assert both_client.get("/replay", follow_redirects=False).headers["location"] == "/replay/"
    assert both_client.get("/replay/readyz").json()["mode"] == "replay"


def test_both_replay_seeks_live_409(both_client):
    s = both_client.post("/replay/api/v1/replay/sessions",
                         json={"start": t(TODAY, 10, 0).isoformat(), "speed": 60}).json()
    r = both_client.patch(f"/replay/api/v1/replay/sessions/{s['session_id']}",
                          json={"at": t(TODAY, 10, 50).isoformat(), "paused": True})
    assert r.status_code == 200 and r.json()["paused"] is True
    # the clock may tick a few microseconds between the seek and the pause in one PATCH
    assert abs(datetime.fromisoformat(r.json()["at"]) - t(TODAY, 10, 50)) < timedelta(seconds=1)
    runs = both_client.get("/replay/api/v1/corridor/runs",
                           params={"session": s["session_id"], "stations": ",".join(STATIONS)})
    assert runs.status_code == 200 and f"100:{TODAY.isoformat()}" in runs.text
    stream = both_client.get("/replay/api/v1/stream", params={"session": s["session_id"], "max_ticks": 2})
    assert stream.status_code == 200 and stream.headers["content-type"].startswith("text/event-stream")
    # sessions are per app: the live app does not know the replay session, and its own 409s
    assert both_client.patch(f"/api/v1/replay/sessions/{s['session_id']}", json={"speed": 1}).status_code == 404
    lid = both_client.post("/api/v1/replay/sessions", json={"speed": 60}).json()["session_id"]
    assert both_client.patch(f"/api/v1/replay/sessions/{lid}", json={"at": t(TODAY, 9, 0).isoformat()}).status_code == 409


def test_both_from_env_never_crashes(monkeypatch, tmp_path):
    monkeypatch.setenv("TLE_ENGINE", "live+lake")
    monkeypatch.setenv("TLE_LAKE", str(tmp_path / "nope"))
    monkeypatch.delenv("TLE_REPLAY_URL", raising=False)
    (tmp_path / "dist").mkdir()
    (tmp_path / "dist" / "index.html").write_text("<html>spa</html>", encoding="utf-8")
    with TestClient(create_app(static_dir=tmp_path / "dist", reports_dir="nowhere")) as c:
        assert c.get("/readyz").status_code == 200 and c.get("/replay/readyz").status_code == 200
        assert c.get("/api/v1/mode").json()["replay_url"] == "/replay/"
        assert c.get("/replay/api/v1/mode").json()["mode"] == "replay"
        assert "spa" in c.get("/").text and "spa" in c.get("/replay/").text
        assert c.get("/replay/api/v1/nope").status_code == 404
