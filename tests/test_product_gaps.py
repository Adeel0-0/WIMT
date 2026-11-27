"""Card C30: product gaps — crowd.report SSE events, rider-state persistence (SQLite at
TLE_RIDER_DB), /chat rate limit, LakeEngine.hold snapshot cache."""
from __future__ import annotations

import time
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from tests.test_api import parse_sse
from tests.test_serve_engine import D1, STATIONS, env, t  # noqa: F401 — `env` is a fixture
from tle.api.app import create_app
from tle.api.routes.alerts import rider_db_path
from tle.api.routes.chat import ChatLimiter
from tle.rider.alerts import AlertService
from tle.rider.contract import CrowdReport, SubscriptionRequest
from tle.serve.fake import FakeEngine

AT = datetime(2026, 11, 20, 6, 40, tzinfo=UTC)
ISO = "2026-11-20T06:40:00Z"
RUN = "12622:2026-11-20"           # at AT: passed NDD, TDD; next EE (FakeEngine)


@pytest.fixture
def client():
    with TestClient(create_app(FakeEngine(), tick_s=0.02, heartbeat_s=0.05)) as c:
        yield c


def _session(c, start=ISO, paused=True):
    return c.post("/api/v1/replay/sessions", json={"start": start, "paused": paused}).json()["session_id"]


def _report(c, sid, reporter, station="EE", kind="stopped"):
    r = c.post("/api/v1/crowd/reports", json={"run_id": RUN, "kind": kind, "near_station": station,
                                              "reporter": reporter, "session": sid})
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------- 1. crowd.report SSE
def test_crowd_report_emits_sse_on_its_session(client):
    sid, other = _session(client), _session(client)
    mine = _report(client, sid, "alice")
    events = parse_sse(client.get("/api/v1/stream", params={"session": sid, "max_ticks": 3}).text)
    crowd = [e for e in events if e.get("event") == "crowd.report"]
    assert len(crowd) == 1 and "id" in crowd[0]
    data = crowd[0]["data"]
    assert data["type"] == "crowd.report" and data["run_id"] == RUN
    rep = CrowdReport.model_validate(data["payload"])
    assert rep.report_id == mine["report_id"] and rep.status == "unverified"
    assert "alice" not in str(data)                                   # raw reporter never leaks
    # another session's stream does not get it
    ev2 = parse_sse(client.get("/api/v1/stream", params={"session": other, "max_ticks": 3}).text)
    assert not [e for e in ev2 if e.get("event") == "crowd.report"]


def test_crowd_corroboration_emits_status_change(client):
    sid = _session(client)
    first = _report(client, sid, "alice")
    # drain the first event, then resume from its id
    events = parse_sse(client.get("/api/v1/stream", params={"session": sid, "max_ticks": 2}).text)
    last_id = max(int(e["id"]) for e in events if "id" in e)
    _report(client, sid, "bob", station="BZA")                         # adjacent -> corroborated
    events = parse_sse(client.get("/api/v1/stream", params={"session": sid, "max_ticks": 3},
                                  headers={"Last-Event-ID": str(last_id)}).text)
    crowd = [CrowdReport.model_validate(e["data"]["payload"])
             for e in events if e.get("event") == "crowd.report"]
    assert {r.status for r in crowd} == {"corroborated"}
    assert first["report_id"] in {r.report_id for r in crowd} and len(crowd) == 2


# ---------------------------------------------------------------- 2. persistence
def test_rider_db_path_env(monkeypatch, tmp_path):
    monkeypatch.delenv("TLE_ALERTS_DB", raising=False)
    monkeypatch.delenv("TLE_RIDER_DB", raising=False)
    assert rider_db_path() is None                    # pytest: in-memory unless configured
    monkeypatch.setenv("TLE_RIDER_DB", str(tmp_path / "r.db"))
    assert rider_db_path() == str(tmp_path / "r.db")
    monkeypatch.setenv("TLE_RIDER_DB", ":memory:")
    assert rider_db_path() is None


def test_persistence_round_trip_across_app_instances(monkeypatch, tmp_path):
    db = tmp_path / "rider.db"
    monkeypatch.setenv("TLE_RIDER_DB", str(db))
    with TestClient(create_app(FakeEngine(), tick_s=0.02)) as c:
        sid = _session(c)
        sub = c.post("/api/v1/alerts/subscriptions",
                     json={"run_id": "12704:2026-11-20", "station": "TEL", "session": sid})
        assert sub.status_code == 201, sub.text
        _report(c, sid, "alice")
        _report(c, sid, "bob", station="BZA")
    assert db.exists()
    with TestClient(create_app(FakeEngine(), tick_s=0.02)) as c2:   # "restart"
        subs = c2.get("/api/v1/alerts/subscriptions", params={"session": sid}).json()
        assert [s["sub_id"] for s in subs] == [sub.json()["sub_id"]]
        rows = c2.get("/api/v1/crowd/reports", params={"at": ISO, "stations": "EE,BZA"}).json()
        assert len(rows) == 2 and all(r["status"] == "corroborated" for r in rows)
        # reporter hashes survive the restart: the same rider is still rate limited
        r = c2.post("/api/v1/crowd/reports", json={"run_id": RUN, "kind": "crowded", "near_station": "EE",
                                                   "reporter": "alice", "at": ISO})
        assert r.status_code == 429
        # retention unchanged: 8 simulated days later the reports are gone (and deleted)
        later = "2026-11-28T07:00:00Z"
        assert c2.get("/api/v1/crowd/reports", params={"at": later, "stations": "EE,BZA",
                                                       "window_min": 7 * 24 * 60}).json() == []
    with TestClient(create_app(FakeEngine(), tick_s=0.02)) as c3:
        assert c3.get("/api/v1/crowd/reports", params={"at": ISO, "stations": "EE,BZA"}).json() == []


def test_alert_events_and_state_survive_restart(tmp_path):
    db = tmp_path / "rider.db"
    eng = FakeEngine()
    svc = AlertService(eng, store_path=db)
    sub = svc.subscribe(SubscriptionRequest(run_id=RUN, station="TEL", kind="leave_by",
                                            travel_to_station_min=600, session="s1"), AT)
    fired = svc.evaluate("s1", AT)
    assert len(fired) == 1 and fired[0].kind == "leave_by"
    svc.close()
    svc2 = AlertService(eng, store_path=db)
    assert [e.alert_id for e in svc2.events("s1")] == [fired[0].alert_id]
    assert svc2.get(sub.sub_id) is not None
    assert svc2.evaluate("s1", AT) == []                 # leave-by already sent: no re-send
    svc2.close()


# ---------------------------------------------------------------- 3. chat rate limit
def _fake_chat_client(n):
    msg = SimpleNamespace(content=[SimpleNamespace(type="text", text="ok")], stop_reason="end_turn",
                          model="fake-model")
    return SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=lambda **kw: msg)))


def test_chat_rate_limit_429(monkeypatch):
    monkeypatch.setenv("TLE_CHAT_PER_MIN", "3")
    monkeypatch.setenv("TLE_CHAT_PER_DAY", "100")
    app = create_app(FakeEngine())
    app.state.chat_client = _fake_chat_client(10)
    body = {"messages": [{"role": "user", "content": "hi"}], "at": ISO}
    with TestClient(app) as c:
        for _ in range(3):
            assert c.post("/api/v1/chat", json=body).status_code == 200
        r = c.post("/api/v1/chat", json=body)
        assert r.status_code == 429
        assert 1 <= int(r.headers["Retry-After"]) <= 60
        assert "try again" in r.json()["detail"].lower()


def test_chat_limiter_windows():
    now = [0.0]
    lim = ChatLimiter(per_min=2, per_day=3, clock=lambda: now[0])
    ip, s1, s2 = ("ip", "a"), ("session", "x"), ("session", "y")
    assert lim.check([ip, s1]) is None and lim.check([ip, s1]) is None
    assert lim.check([ip, s1]) == 60                      # per-minute window
    assert lim.check([("ip", "b"), s1]) == 60             # same session from another IP
    now[0] = 61
    assert lim.check([ip, s2]) is None                    # minute passed
    wait = lim.check([ip, s2])
    assert wait is not None and wait > 3600               # 3/day used by this IP
    now[0] = 86_401
    assert lim.check([ip, s2]) is None


def test_chat_without_key_still_503(client, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    for _ in range(8):                                    # 503s do not use up the quota
        r = client.post("/api/v1/chat", json={"messages": [{"role": "user", "content": "hi"}], "at": ISO})
        assert r.status_code == 503


# ---------------------------------------------------------------- 4. hold snapshot cache
def test_hold_cache_identical_and_faster(env, monkeypatch):  # noqa: F811
    import importlib

    P = importlib.import_module("tle.network.propagate")

    eng = env["eng"]
    eng._hold_cache.clear()
    calls = []
    real = P.snapshot_from_lake
    monkeypatch.setattr(P, "snapshot_from_lake", lambda *a, **k: calls.append(a[2]) or real(*a, **k))
    run = env["runs"]["a"]
    t0 = time.perf_counter()
    cold = eng.hold(STATIONS, t(D1, 10, 50).replace(second=10), run, "S3", 15)
    t_cold = time.perf_counter() - t0
    t0 = time.perf_counter()
    warm = eng.hold(STATIONS, t(D1, 10, 50).replace(second=40), run, "S3", 15)
    t_warm = time.perf_counter() - t0
    assert len(calls) == 1 and calls[0] == t(D1, 10, 50)          # snapshot at the floored minute
    assert [r.model_dump() for r in warm] == [r.model_dump() for r in cold]
    # identical to an uncached computation at the same minute
    eng._hold_cache.clear()
    fresh = eng.hold(STATIONS, t(D1, 10, 50), run, "S3", 15)
    assert [r.model_dump() for r in fresh] == [r.model_dump() for r in cold]
    assert len(calls) == 2
    # a different minute or station list is a different snapshot
    eng.hold(STATIONS, t(D1, 10, 51), run, "S3", 15)
    assert len(calls) == 3
    assert t_warm < t_cold
