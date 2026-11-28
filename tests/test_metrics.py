"""/metrics tests (card C26): Prometheus text format against FakeEngine."""
from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from tle.api.app import create_app
from tle.api.metrics import BUCKETS, Metrics, _labels
from tle.serve.fake import DEFAULT_START, FakeEngine

LINE = re.compile(r'^tle_[a-z_]+(\{([a-z_]+="[^"]*",?)*\})? [-+0-9.eInf]+$')


def parse(text: str) -> dict[str, float]:
    out = {}
    for ln in text.splitlines():
        if not ln or ln.startswith("#"):
            continue
        assert LINE.match(ln), ln
        k, v = ln.rsplit(" ", 1)
        out[k] = float(v)
    return out


@pytest.fixture
def client(tmp_path):
    # static_dir points nowhere so unmatched paths 404 instead of hitting the SPA fallback
    with TestClient(create_app(FakeEngine(), static_dir=tmp_path / "none", tick_s=0.01,
                               heartbeat_s=0.05)) as c:
        yield c


def test_metrics_format_and_core_series(client):
    r = client.get("/metrics")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain; version=0.0.4")
    m = parse(r.text)
    assert m['tle_engine_loaded{engine="fake"}'] == 1
    assert m["tle_replay_sessions"] == 0
    assert m["tle_sse_active_streams"] == 0
    assert m["tle_ledger_rows_pending"] == 0
    assert m['tle_alert_subscriptions{state="idle"}'] == 0
    assert "tle_engine_warmup_seconds" in m
    assert m['tle_build_info{version="0.4.0"}'] == 1
    assert "# TYPE tle_http_request_duration_seconds histogram" in r.text


def test_request_counter_uses_route_template(client):
    for _ in range(3):
        assert client.get("/healthz").status_code == 200
    client.get("/api/v1/runs/12704:2026-11-20")
    client.get("/api/v1/runs/does-not-exist")
    client.get("/no/such/thing")
    m = parse(client.get("/metrics").text)
    assert m['tle_http_requests_total{method="GET",route="/healthz",status="200"}'] == 3
    runs = {k: v for k, v in m.items()
            if k.startswith('tle_http_requests_total{method="GET",route="/api/v1/runs/{run_id}"')}
    assert sum(runs.values()) == 2 and len(runs) >= 1   # raw run ids never become labels
    assert not any("12704" in k for k in m)
    assert m['tle_http_requests_total{method="GET",route="unmatched",status="404"}'] == 1
    # histogram is cumulative and +Inf == count
    base = 'method="GET",route="/healthz"'
    assert m[f'tle_http_request_duration_seconds_bucket{{{base},le="+Inf"}}'] == 3
    assert m[f'tle_http_request_duration_seconds_count{{{base}}}'] == 3
    counts = [m[f'tle_http_request_duration_seconds_bucket{{{base},le="{b!r}"}}'] for b in BUCKETS]
    assert counts == sorted(counts)


def test_sessions_and_sse(client):
    start = DEFAULT_START.isoformat().replace("+00:00", "Z")
    sid = client.post("/api/v1/replay/sessions", json={"start": start, "speed": 60}).json()["session_id"]
    r = client.get("/api/v1/stream", params={"session": sid, "max_ticks": 2})
    assert r.status_code == 200
    m = parse(client.get("/metrics").text)
    assert m["tle_replay_sessions"] == 1
    assert m["tle_sse_active_streams"] == 0      # stream closed again
    assert m['tle_http_requests_total{method="GET",route="/api/v1/stream",status="200"}'] == 1


def test_sse_gauge_tracks_open_streams():
    mt = Metrics()
    mt.sse(+1)
    mt.sse(+1)
    mt.sse(-1)
    assert mt.sse_active == 1


class _Ledger:
    _flushed = 4

    def __len__(self):
        return 10


class _Sub:
    def __init__(self, state):
        self.state = state


class _Alerts:
    def list(self, session=None):
        return [_Sub("idle"), _Sub("idle"), _Sub("cooldown")]


def test_ledger_and_alerts_gauges():
    eng = FakeEngine()
    eng.ledger = _Ledger()
    app = create_app(eng)
    with TestClient(app) as c:
        app.state.alerts = _Alerts()
        m = parse(c.get("/metrics").text)
    assert m["tle_ledger_rows_pending"] == 6
    assert m['tle_alert_subscriptions{state="idle"}'] == 2
    assert m['tle_alert_subscriptions{state="cooldown"}'] == 1
    assert m['tle_alert_subscriptions{state="pending"}'] == 0


def test_warmup_measured_when_engine_loaded_at_startup(monkeypatch):
    monkeypatch.setenv("TLE_ENGINE", "fake")
    app = create_app()
    with TestClient(app) as c:
        m = parse(c.get("/metrics").text)
    assert m['tle_engine_loaded{engine="fake"}'] == 1
    assert m["tle_engine_warmup_seconds"] >= 0
    assert app.state.metrics.warmup_s is not None


def test_metrics_not_shadowed_by_spa(tmp_path):
    (tmp_path / "index.html").write_text("<html>spa</html>", encoding="utf-8")
    with TestClient(create_app(FakeEngine(), static_dir=tmp_path)) as c:
        r = c.get("/metrics")
        assert r.status_code == 200 and r.text.startswith("# HELP")
        assert "spa" in c.get("/some/page").text


def test_label_escaping():
    assert _labels(a='x"y\\z\n') == '{a="x\\"y\\\\z\\n"}'
