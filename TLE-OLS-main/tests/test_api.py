"""API tests (card C16): every route against FakeEngine, replay sessions, SSE, static serving."""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from pydantic import TypeAdapter

from tle.api.app import create_app, load_engine
from tle.api.replay import SessionManager
from tle.serve.contract import (
    BZA_CORRIDOR, BoardRow, CorridorStation, ExplainView, HoldRow, ReplayInfo, RunSummary,
    RunView, StopForecast, StreamEvent,
)
from tle.serve.fake import DEFAULT_START, FakeEngine

AT = (DEFAULT_START + timedelta(minutes=50)).isoformat().replace("+00:00", "Z")
RUN = "12704:2026-11-20"


@pytest.fixture
def client():
    with TestClient(create_app(FakeEngine(), tick_s=0.02, heartbeat_s=0.05)) as c:
        yield c


def ok(r, model=None):
    assert r.status_code == 200, r.text
    body = r.json()
    if model is not None:
        TypeAdapter(model).validate_python(body)
    return body


def parse_sse(text: str) -> list[dict]:
    out = []
    for block in text.split("\n\n"):
        ev: dict = {}
        for line in block.splitlines():
            if line.startswith(":"):
                ev.setdefault("comments", []).append(line)
            elif ":" in line:
                k, v = line.split(":", 1)
                ev[k] = v.strip()
        if "event" in ev:
            ev["data"] = json.loads(ev["data"])
            StreamEvent.model_validate(ev["data"])
        if ev:
            out.append(ev)
    return out


# -- routes --------------------------------------------------------------------------------
def test_health_and_ready(client):
    assert ok(client.get("/healthz")) == {"status": "ok"}
    # The web client probes the /api/v1 alias to choose live vs mock mode.
    assert ok(client.get("/api/v1/healthz")) == {"status": "ok"}
    assert ok(client.get("/api/v1/readyz"))["status"] == "ready"
    assert ok(client.get("/readyz"))["engine"] == "fake"


def test_replay_info_and_corridor(client):
    info = ok(client.get("/api/v1/replay/info"), ReplayInfo)
    assert [c["station"] for c in info["corridor"]] == BZA_CORRIDOR
    sub = ok(client.get("/api/v1/corridor", params={"stations": "EE,BZA,TEL"}), list[CorridorStation])
    assert [c["station"] for c in sub] == ["EE", "BZA", "TEL"] and sub[0]["offset_min"] == 0
    assert client.get("/api/v1/corridor", params={"stations": "XXX"}).status_code == 422


def test_corridor_runs(client):
    runs = ok(client.get("/api/v1/corridor/runs", params={"at": AT}), list[RunSummary])
    assert len(runs) >= 8
    tiers = {r["tier"] for r in runs}
    assert {"FRESH", "EXCEPTION"} <= tiers
    assert client.get("/api/v1/corridor/runs").status_code == 422           # no at, no session
    assert client.get("/api/v1/corridor/runs", params={"at": "yesterday"}).status_code == 422
    assert client.get("/api/v1/corridor/runs", params={"session": "nope"}).status_code == 404


def test_quiet_train_walks_the_ladder():
    eng = FakeEngine()
    seen = []
    for m in range(0, 200, 5):
        for r in eng.corridor_runs(BZA_CORRIDOR, DEFAULT_START + timedelta(minutes=m)):
            if r.train_no == "12841" and (not seen or seen[-1] != r.tier):
                seen.append(r.tier)
    assert seen == ["FRESH", "AGING", "STALE", "DARK"]


def test_find_and_run_view(client):
    assert ok(client.get("/api/v1/runs/find", params={"train_no": "12704", "date": "2026-11-20"})) == {"run_id": RUN}
    assert client.get("/api/v1/runs/find", params={"train_no": "99999", "date": "2026-11-20"}).status_code == 404
    assert client.get("/api/v1/runs/find", params={"train_no": "12704", "date": "bad"}).status_code == 422
    view = ok(client.get(f"/api/v1/runs/{quote(RUN, safe='')}", params={"at": AT}), RunView)
    tel = next(s for s in view["stops"] if s["station"] == "TEL")
    assert tel["status"] == "next" and tel["forecast"]["overdue"] is True
    assert client.get("/api/v1/runs/99999:2026-11-20", params={"at": AT}).status_code == 404


def test_history_board_explain(client):
    hist = ok(client.get(f"/api/v1/runs/{RUN}/stops/5/history", params={"at": AT}), list[StopForecast])
    assert len(hist) >= 3 and len({h["fc_id"] for h in hist}) == len(hist)
    assert client.get(f"/api/v1/runs/{RUN}/stops/99/history", params={"at": AT}).status_code == 404
    assert client.get(f"/api/v1/runs/{RUN}/stops/x/history", params={"at": AT}).status_code == 422
    board = ok(client.get("/api/v1/stations/BZA/board", params={"at": AT, "window": 180}), list[BoardRow])
    assert board
    assert client.get("/api/v1/stations/ZZZ/board", params={"at": AT}).status_code == 404
    assert client.get("/api/v1/stations/BZA/board", params={"at": AT, "window": 0}).status_code == 422
    fc_id = hist[-1]["fc_id"]
    ex = ok(client.get(f"/api/v1/forecasts/{quote(fc_id, safe='')}/explain"), ExplainView)
    assert ex["fc_id"] == fc_id and ex["contributions"]
    assert client.get("/api/v1/forecasts/nope/explain").status_code == 404


def test_hold(client):
    body = {"stations": BZA_CORRIDOR, "at": AT, "run_id": "12711:2026-11-20", "station": "BZA", "minutes": 10}
    rows = ok(client.post("/api/v1/scenarios/hold", json=body), list[HoldRow])
    assert len(rows) == 3 and all(r["hypothetical"] for r in rows) and rows[0]["delta_min"] == 10
    assert client.post("/api/v1/scenarios/hold", json={**body, "run_id": "x:2026-11-20"}).status_code == 404
    assert client.post("/api/v1/scenarios/hold", json={**body, "minutes": -1}).status_code == 422
    assert client.post("/api/v1/scenarios/hold", json={**body, "station": "QQQ"}).status_code == 422


def test_scoreboard(client):
    sb = ok(client.get("/api/v1/scoreboard"))
    assert "Overall (test)" in sb["tables"] and sb["tables"]["Overall (test)"]["rows"]
    assert len(sb["lag_stress"]) >= 5 and isinstance(sb["lag_stress"][0]["mae_lgbm_q"], float)


def test_scoreboard_missing(tmp_path):
    with TestClient(create_app(FakeEngine(), reports_dir=tmp_path)) as c:
        assert c.get("/api/v1/scoreboard").status_code == 404


def test_cors(client):
    r = client.options("/api/v1/replay/info", headers={
        "Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"})
    assert r.headers.get("access-control-allow-origin") == "http://localhost:5173"


def test_engine_fallback(monkeypatch):
    monkeypatch.setenv("TLE_ENGINE", "lake")
    monkeypatch.setenv("TLE_LAKE", "does/not/exist")
    eng = load_engine()      # LakeEngine missing or failing -> fake, never raises
    assert eng is not None and hasattr(eng, "corridor_runs")
    monkeypatch.setenv("TLE_ENGINE", "fake")
    with TestClient(create_app(reports_dir="nowhere")) as c:   # engine chosen in lifespan
        assert ok(c.get("/readyz"))["engine"] == "fake"


# -- replay sessions -----------------------------------------------------------------------
def test_replay_sessions(client):
    s = client.post("/api/v1/replay/sessions", json={"start": AT, "speed": 60})
    assert s.status_code == 201
    info = s.json()
    sid = info["session_id"]
    assert info["speed"] == 60 and info["paused"] is False
    p = ok(client.patch(f"/api/v1/replay/sessions/{sid}", json={"paused": True}))
    assert p["paused"] is True
    t1 = ok(client.get(f"/api/v1/replay/sessions/{sid}"))["at"]
    t2 = ok(client.get(f"/api/v1/replay/sessions/{sid}"))["at"]
    assert t1 == t2                                                    # paused clock holds
    target = "2026-11-20T07:30:00Z"
    p = ok(client.patch(f"/api/v1/replay/sessions/{sid}", json={"at": target, "speed": 600}))
    assert datetime.fromisoformat(p["at"]) == datetime.fromisoformat(target) and p["speed"] == 600
    p = ok(client.patch(f"/api/v1/replay/sessions/{sid}", json={"paused": False}))
    assert p["paused"] is False
    # session clock supplies `at`
    ok(client.get("/api/v1/corridor/runs", params={"session": sid}), list[RunSummary])
    ok(client.get(f"/api/v1/runs/{RUN}", params={"session": sid}), RunView)
    # defaults + errors
    d = client.post("/api/v1/replay/sessions")
    assert d.status_code == 201 and d.json()["at"].startswith("2026-11-20T06:00")
    assert client.patch("/api/v1/replay/sessions/nope", json={"paused": True}).status_code == 404
    assert client.post("/api/v1/replay/sessions", json={"speed": 0}).status_code == 422
    assert client.patch(f"/api/v1/replay/sessions/{sid}", json={"at": "nonsense"}).status_code == 422


def test_session_limits():
    now = [0.0]
    mgr = SessionManager(monotonic=lambda: now[0])
    first = mgr.create(DEFAULT_START, 60)
    for _ in range(25):
        mgr.create(DEFAULT_START, 60)
    assert len(mgr) == 20 and mgr.get(first.id) is None               # LRU evicted
    keep = mgr.create(DEFAULT_START, 60)
    now[0] = 2 * 3600 + 1
    assert mgr.get(keep.id) is None and len(mgr) == 0                 # idle expiry


# -- SSE -----------------------------------------------------------------------------------
def test_sse_stream_and_resume(client):
    sid = client.post("/api/v1/replay/sessions",
                      json={"start": "2026-11-20T06:30:00Z", "speed": 3000}).json()["session_id"]
    r = client.get("/api/v1/stream", params={"session": sid, "max_ticks": 25})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(r.text)
    kinds = [e.get("event") for e in events]
    assert kinds.count("clock") == 25
    clocks = [datetime.fromisoformat(e["data"]["at"]) for e in events if e.get("event") == "clock"]
    assert clocks[-1] > clocks[0]                                     # simulated time advances
    changes = [e for e in events if e.get("event") in ("run.status", "freshness.changed", "forecast.revised")]
    assert all("id" in e for e in changes) and "clock" not in [e.get("event") for e in changes if "id" in e]
    assert {"run.status", "forecast.revised"} <= {e["event"] for e in changes}
    assert any("comments" in e for e in events)                       # heartbeat comment
    ids = [int(e["id"]) for e in changes]
    assert ids == sorted(ids) and ids[0] == 1

    # resume: replay everything after id k from the ring buffer, then continue live
    k = ids[len(ids) // 2]
    r2 = client.get("/api/v1/stream", params={"session": sid, "max_ticks": 1},
                    headers={"Last-Event-ID": str(k)})
    ev2 = [e for e in parse_sse(r2.text) if "id" in e]
    replayed = [int(e["id"]) for e in ev2 if int(e["id"]) <= ids[-1]]
    assert replayed == [i for i in ids if i > k]
    # after resume the stream continues from session state: no full re-snapshot of "new" runs
    fresh = [e for e in ev2 if int(e["id"]) > ids[-1]]
    assert not any(e["data"]["payload"].get("new") for e in fresh)

    assert client.get("/api/v1/stream", params={"session": "nope"}).status_code == 404
    assert client.get("/api/v1/stream", params={"session": sid, "stations": "QQQ"}).status_code == 422
    assert client.get("/api/v1/stream").status_code == 422


# -- static ------------------------------------------------------------------------------
def test_static_spa(tmp_path):
    (tmp_path / "index.html").write_text("<html>spa</html>", encoding="utf-8")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    with TestClient(create_app(FakeEngine(), static_dir=tmp_path)) as c:
        assert "spa" in c.get("/").text
        assert c.get("/assets/app.js").text == "console.log(1)"
        assert "spa" in c.get("/runs/some/deep/link").text            # SPA fallback
        assert c.get("/api/v1/nope").status_code == 404               # API not swallowed
        (tmp_path.parent / "secret.txt").write_text("[secret]", encoding="utf-8")
        for path in ("/../secret.txt", "/..%2Fsecret.txt", "/assets/..%2F..%2Fsecret.txt"):
            assert "[secret]" not in c.get(path).text                 # no path traversal
        ok(c.get("/api/v1/replay/info"), ReplayInfo)
