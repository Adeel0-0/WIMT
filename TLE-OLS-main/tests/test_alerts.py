"""Card C20: alert state machine, channels, routes and SSE alert events.

No network: Telegram is exercised only through a fake transport.
"""
from __future__ import annotations

import sys
import types
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from tests.test_api import parse_sse
from tle.api.app import create_app
from tle.rider.alerts import AlertService, hash_id, ist
from tle.rider.channels import InAppChannel, TelegramChannel, md_escape, telegram_from_env
from tle.rider.contract import AlertEvent, SubscriptionRequest
from tle.serve.contract import Evidence, RunView, StopForecast, StopView, Window
from tle.serve.fake import FakeEngine

T0 = datetime(2026, 11, 20, 15, 0, tzinfo=UTC)
RUN = "12712:2026-11-20"


@pytest.fixture(autouse=True)
def _no_telegram_env(monkeypatch):
    for k in ("TELEGRAM_BOT_TOKEN", "TLE_TELEGRAM_SEND", "TLE_ALERTS_DB"):
        monkeypatch.delenv(k, raising=False)


class ScriptedEngine:
    """run_view whose single forecast at BZA is set by the test (eta offset in minutes)."""

    def __init__(self):
        self.eta_min = 70.0
        self.issue = 0
        self.tier = "FRESH"
        self.passed = False

    def set(self, eta_min: float, new_issue: bool = True, tier: str = "FRESH"):
        self.eta_min, self.tier = eta_min, tier
        self.issue += int(new_issue)

    def run_view(self, run_id: str, at: datetime) -> RunView:
        if run_id != RUN:
            raise KeyError(run_id)
        eta = T0 + timedelta(minutes=self.eta_min)
        dark = self.tier == "DARK"
        fc = StopForecast(fc_id=f"{RUN}|2|{self.issue}", issued_at=at, tier=self.tier,
                          eta=None if dark else eta,
                          window=None if dark else Window(lo=eta - timedelta(minutes=9),
                                                          hi=eta + timedelta(minutes=12)),
                          carry_forward=eta)
        stops = [StopView(seq=1, station="NDO", sched_arr=T0, sched_dep=T0, status="passed"),
                 StopView(seq=2, station="BZA", sched_arr=T0 + timedelta(minutes=60),
                          sched_dep=T0 + timedelta(minutes=62),
                          status="passed" if self.passed else "next",
                          forecast=None if self.passed else fc)]
        return RunView(run_id=RUN, train_no="12712", service_date=date(2026, 11, 20), as_of=at,
                       status="running", tier=self.tier,
                       evidence=Evidence(event="DEP", station="NDO", seq=1,
                                         at=T0 + timedelta(minutes=3), age_min=5, delay_min=10),
                       stops=stops)


def _svc(**kw):
    eng = ScriptedEngine()
    return eng, AlertService(eng, **kw)


def _sub(svc, **kw):
    req = SubscriptionRequest(run_id=RUN, station="BZA", session="s1", **kw)
    return svc.subscribe(req, T0)


# -- state machine ---------------------------------------------------------------------------
def test_baseline_small_change_and_confirmations():
    eng, svc = _svc()
    sub = _sub(svc, threshold_min=10)
    at = T0
    assert svc.evaluate("s1", at) == []                       # baseline only
    assert svc.get(sub.sub_id).last_sent_eta == T0 + timedelta(minutes=70)

    eng.set(75)                                                # small change
    assert svc.evaluate("s1", at := at + timedelta(minutes=1)) == []
    assert svc.get(sub.sub_id).state == "idle"

    eng.set(100)                                               # big change, 1st issue
    assert svc.evaluate("s1", at := at + timedelta(minutes=1)) == []
    assert svc.get(sub.sub_id).state == "pending"
    eng.set(100, new_issue=False)                              # same issue re-read: no confirm
    assert svc.evaluate("s1", at := at + timedelta(minutes=1)) == []

    eng.set(101)                                               # 2nd issue confirms -> SEND
    [ev] = svc.evaluate("s1", at := at + timedelta(minutes=1))
    assert ev.kind == "eta_change" and ev.delivered and ev.channel == "in_app"
    assert ev.body == ("12712 to BZA now expected 22:11 (window 22:02–22:23), was 21:40. "
                       "Last report: left NDO 20:33.")
    assert ev.unsubscribe_url == f"/api/v1/alerts/unsubscribe/{svc.token_for(sub.sub_id)}"
    s = svc.get(sub.sub_id)
    assert s.state == "cooldown" and s.last_sent_eta == T0 + timedelta(minutes=101)
    assert svc.events("s1") == [ev]
    assert svc.events("other") == []


def test_reverted_and_cooldown():
    eng, svc = _svc()
    sub = _sub(svc, threshold_min=10)
    at = T0
    svc.evaluate("s1", at)
    eng.set(95)
    svc.evaluate("s1", at := at + timedelta(minutes=1))
    assert svc.get(sub.sub_id).state == "pending"
    eng.set(72)                                                # reverted
    assert svc.evaluate("s1", at := at + timedelta(minutes=1)) == []
    assert svc.get(sub.sub_id).state == "idle"
    eng.set(95)                                                # needs 2 fresh confirmations again
    assert svc.evaluate("s1", at := at + timedelta(minutes=1)) == []
    eng.set(96)
    assert len(svc.evaluate("s1", at := at + timedelta(minutes=1))) == 1
    sent_at = at

    # inside the 10-minute cooldown nothing is sent, even for a confirmed big change
    for i in range(1, 9):
        eng.set(130 + i)
        assert svc.evaluate("s1", sent_at + timedelta(minutes=i)) == []
    # after the cooldown: back to IDLE against the last *sent* ETA (96), confirm twice
    eng.set(140)
    assert svc.evaluate("s1", sent_at + timedelta(minutes=10)) == []
    eng.set(141)
    [ev] = svc.evaluate("s1", sent_at + timedelta(minutes=11))
    assert "was 22:06" in ev.body and "now expected 22:51" in ev.body


def test_dark_forecast_and_passed_stop_never_alert():
    eng, svc = _svc()
    _sub(svc)
    svc.evaluate("s1", T0)
    for i in range(1, 4):
        eng.set(200 + i, tier="DARK")
        assert svc.evaluate("s1", T0 + timedelta(minutes=i)) == []
    eng.passed = True
    assert svc.evaluate("s1", T0 + timedelta(minutes=5)) == []


def test_expiry():
    eng, svc = _svc()
    sub = _sub(svc)
    assert sub.expires_at == T0 + timedelta(minutes=70) + timedelta(hours=1)   # run end + 1 h
    assert svc.has_subscriptions("s1")
    assert svc.evaluate("s1", sub.expires_at + timedelta(minutes=1)) == []
    assert svc.get(sub.sub_id).state == "expired"
    assert not svc.has_subscriptions("s1")
    eng.set(300)
    assert svc.evaluate("s1", sub.expires_at + timedelta(minutes=2)) == []


def test_validation():
    _, svc = _svc()
    with pytest.raises(KeyError):
        svc.subscribe(SubscriptionRequest(run_id="nope:2026-11-20", station="BZA"), T0)
    with pytest.raises(ValueError, match="not a stop"):
        svc.subscribe(SubscriptionRequest(run_id=RUN, station="OGL"), T0)
    with pytest.raises(ValueError, match="telegram_chat_id"):
        svc.subscribe(SubscriptionRequest(run_id=RUN, station="BZA", channel="telegram"), T0)
    with pytest.raises(ValueError, match="travel_to_station_min"):
        svc.subscribe(SubscriptionRequest(run_id=RUN, station="BZA", kind="leave_by"), T0)
    with pytest.raises(ValueError, match="outbound_run_id"):
        svc.subscribe(SubscriptionRequest(run_id=RUN, station="BZA", kind="connection_risk"), T0)


# -- leave_by --------------------------------------------------------------------------------
def test_leave_by_uses_early_bound_and_is_suppressed_when_stale():
    eng, svc = _svc()
    eng.set(70, tier="STALE")                     # early bound = T0+61; leave at T0+61-20-10 = T0+31
    _sub(svc, kind="leave_by", travel_to_station_min=20)
    for m in (0, 31, 40, 50):
        assert svc.evaluate("s1", T0 + timedelta(minutes=m)) == []     # STALE: never advise
    eng.set(70, tier="DARK")
    assert svc.evaluate("s1", T0 + timedelta(minutes=51)) == []
    eng.set(70, tier="FRESH")
    [ev] = svc.evaluate("s1", T0 + timedelta(minutes=52))
    assert ev.kind == "leave_by"
    assert "Leave by 21:01" in ev.body and "early end of its arrival window (21:31" in ev.body
    assert svc.evaluate("s1", T0 + timedelta(minutes=53)) == []        # fires once


def test_leave_by_waits_until_due():
    eng, svc = _svc()
    _sub(svc, kind="leave_by", travel_to_station_min=20)
    assert svc.evaluate("s1", T0 + timedelta(minutes=30)) == []
    assert len(svc.evaluate("s1", T0 + timedelta(minutes=31))) == 1


# -- connection_risk -------------------------------------------------------------------------
def test_connection_risk_with_and_without_module(monkeypatch):
    eng, svc = _svc()
    _sub(svc, kind="connection_risk", outbound_run_id=RUN)
    monkeypatch.setitem(sys.modules, "tle.rider.connection", None)    # module missing
    assert svc.evaluate("s1", T0) == []

    labels = iter(["comfortable", "comfortable", "tight", "tight", "comfortable", "at_risk"])
    fake = types.ModuleType("tle.rider.connection")
    fake.assess = lambda engine, req, at: types.SimpleNamespace(label=next(labels),
                                                                margin_worst_min=3.0)
    monkeypatch.setitem(sys.modules, "tle.rider.connection", fake)
    fired = [svc.evaluate("s1", T0 + timedelta(minutes=i)) for i in range(1, 7)]
    kinds = [[e.kind for e in f] for f in fired]
    assert kinds == [[], [], ["connection_risk"], [], [], ["connection_risk"]]
    assert "now tight (was comfortable)" in fired[2][0].body

    fake.assess = lambda *a: (_ for _ in ()).throw(RuntimeError("boom"))   # failure is skipped
    assert svc.evaluate("s1", T0 + timedelta(minutes=8)) == []


# -- unsubscribe + persistence ---------------------------------------------------------------
def test_unsubscribe_token_and_sqlite(tmp_path):
    db = tmp_path / "alerts.db"
    _, svc = _svc(store_path=db)
    sub = _sub(svc, channel="telegram", telegram_chat_id="123456")
    tok = svc.token_for(sub.sub_id)
    svc.close()

    _, svc2 = _svc(store_path=db)                                     # reload from SQLite
    [again] = svc2.list("s1")
    assert again.sub_id == sub.sub_id and again.telegram_chat_id == "123456"
    assert svc2.unsubscribe_token(tok).sub_id == sub.sub_id
    assert svc2.unsubscribe_token(tok) is None and svc2.list() == []
    svc2.close()
    _, svc3 = _svc(store_path=db)
    assert svc3.list() == []
    svc3.close()


def test_chat_ids_are_hashed_in_logs(caplog):
    _, svc = _svc()
    with caplog.at_level("INFO", logger="tle.rider.alerts"):
        _sub(svc, channel="telegram", telegram_chat_id="987654321")
    assert "987654321" not in caplog.text and hash_id("987654321") in caplog.text


# -- channels --------------------------------------------------------------------------------
class FakeTransport:
    def __init__(self):
        self.sent: list[tuple[str, str]] = []

    def send(self, chat_id, text):
        self.sent.append((chat_id, text))


class Mono:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _event(**kw) -> AlertEvent:
    base = dict(alert_id="a1", sub_id="s", at=T0, kind="eta_change", title="12712 at BZA: 31 min later",
                body="12712 to BZA now expected 22:11 (window 22:02–22:23), was 21:40.",
                run_id=RUN, station="BZA", channel="telegram", delivered=False,
                unsubscribe_url="/api/v1/alerts/unsubscribe/tok_en-1")
    base.update(kw)
    return AlertEvent(**base)


def _tg_sub(chat="42"):
    from tle.rider.contract import Subscription
    return Subscription(run_id=RUN, station="BZA", channel="telegram", telegram_chat_id=chat,
                        sub_id="s", created_at=T0, expires_at=T0 + timedelta(hours=3))


def test_telegram_formatting_and_rate_limit():
    tr, mono = FakeTransport(), Mono()
    ch = TelegramChannel("test-token", tr, base_url="https://rail.example/", monotonic=mono)
    assert ch.send(_tg_sub(), _event()) == (True, None)
    chat, text = tr.sent[0]
    assert chat == "42"
    assert text.startswith("*12712 at BZA: 31 min later*\n")
    assert r"\(window 22:02–22:23\), was 21:40\." in text
    assert "(https://rail.example/api/v1/alerts/unsubscribe/tok_en-1)" in text
    assert md_escape("a_b*c[d]") == r"a\_b\*c\[d\]"

    mono.t += 5
    ok, why = ch.send(_tg_sub(), _event())
    assert not ok and "rate limited" in why and len(tr.sent) == 1
    assert ch.send(_tg_sub("43"), _event())[0]                    # other chat unaffected
    mono.t += 5.1
    assert ch.send(_tg_sub(), _event())[0] and len(tr.sent) == 3


def test_telegram_disabled_without_token_or_opt_in():
    ok, why = TelegramChannel(None, FakeTransport()).send(_tg_sub(), _event())
    assert not ok and "TELEGRAM_BOT_TOKEN" in why
    assert not telegram_from_env({}).enabled
    assert not telegram_from_env({"TELEGRAM_BOT_TOKEN": "x"}).enabled    # token alone: no opt-in

    class Boom:
        def send(self, chat_id, text):
            raise ConnectionError("down")
    assert TelegramChannel("t", Boom()).send(_tg_sub(), _event()) == (False, "telegram send failed: ConnectionError")


def test_service_delivers_via_telegram_and_keeps_in_app_copy():
    eng = ScriptedEngine()
    tr = FakeTransport()
    svc = AlertService(eng, channels={"telegram": TelegramChannel("t", tr)})
    _sub(svc, channel="telegram", telegram_chat_id="42", threshold_min=10)
    svc.evaluate("s1", T0)
    eng.set(100)
    svc.evaluate("s1", T0 + timedelta(minutes=1))
    eng.set(101)
    [ev] = svc.evaluate("s1", T0 + timedelta(minutes=2))
    assert ev.delivered and ev.channel == "telegram" and len(tr.sent) == 1
    assert svc.events("s1")[0].alert_id == ev.alert_id

    svc_off = AlertService(eng, channels={"telegram": TelegramChannel(None, None)})
    eng.set(70)
    _sub(svc_off, channel="telegram", telegram_chat_id="42")
    svc_off.evaluate("s1", T0)
    eng.set(100); svc_off.evaluate("s1", T0 + timedelta(minutes=1))
    eng.set(101)
    [ev2] = svc_off.evaluate("s1", T0 + timedelta(minutes=2))
    assert not ev2.delivered and svc_off.deliveries[-1][3].startswith("telegram disabled")


def test_in_app_ring():
    ch = InAppChannel(size=2)
    for i in range(3):
        ch.store("s", _event(alert_id=str(i)))
    assert [e.alert_id for e in ch.list("s")] == ["2", "1"]
    assert ist(datetime(2026, 11, 20, 15, 9, tzinfo=UTC)) == "20:39"


# -- API -------------------------------------------------------------------------------------
@pytest.fixture
def client():
    with TestClient(create_app(FakeEngine(), tick_s=0.02, heartbeat_s=0.05)) as c:
        yield c


def _session(client, start="2026-11-20T06:50:00Z", speed=3000):
    r = client.post("/api/v1/replay/sessions", json={"start": start, "speed": speed})
    return r.json()["session_id"]


def test_routes(client):
    sid = _session(client, speed=1)
    r = client.post("/api/v1/alerts/subscriptions",
                    json={"run_id": "12704:2026-11-20", "station": "TEL", "session": sid})
    assert r.status_code == 201, r.text
    sub = r.json()
    assert sub["state"] == "idle" and sub["expires_at"] > sub["created_at"]
    assert [s["sub_id"] for s in client.get("/api/v1/alerts/subscriptions",
                                            params={"session": sid}).json()] == [sub["sub_id"]]
    assert client.get("/api/v1/alerts/subscriptions", params={"session": "zz"}).json() == []
    assert client.get("/api/v1/alerts", params={"session": sid}).json() == []

    bad = {"run_id": "99999:2026-11-20", "station": "TEL", "session": sid}
    assert client.post("/api/v1/alerts/subscriptions", json=bad).status_code == 404
    bad = {"run_id": "12704:2026-11-20", "station": "XXX", "session": sid}
    assert client.post("/api/v1/alerts/subscriptions", json=bad).status_code == 422
    bad = {"run_id": "12704:2026-11-20", "station": "TEL", "session": "nope"}
    assert client.post("/api/v1/alerts/subscriptions", json=bad).status_code == 404
    bad = {"run_id": "12704:2026-11-20", "station": "TEL", "channel": "telegram"}
    assert client.post("/api/v1/alerts/subscriptions", json=bad,
                       params={"at": "2026-11-20T06:50:00Z"}).status_code == 422

    assert client.delete(f"/api/v1/alerts/subscriptions/{sub['sub_id']}").status_code == 204
    assert client.delete(f"/api/v1/alerts/subscriptions/{sub['sub_id']}").status_code == 404

    r = client.post("/api/v1/alerts/subscriptions",
                    json={"run_id": "12704:2026-11-20", "station": "TEL", "session": sid})
    tok = client.app.state.alerts.token_for(r.json()["sub_id"])
    page = client.get(f"/api/v1/alerts/unsubscribe/{tok}")
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
    assert "Alerts stopped" in page.text and "12704 at TEL" in page.text
    again = client.get(f"/api/v1/alerts/unsubscribe/{tok}")
    assert again.status_code == 404 and "already been used" in again.text


def test_sse_emits_alert_for_stalled_train(client):
    # 12704 stalls between BZA and TEL for 50 min; when reports resume every downstream ETA
    # jumps ~50 min. At 3000x and ~60 simulated s per tick the alert lands within ~45 ticks.
    sid = _session(client)
    r = client.post("/api/v1/alerts/subscriptions",
                    json={"run_id": "12704:2026-11-20", "station": "BPP", "session": sid})
    assert r.status_code == 201
    r = client.get("/api/v1/stream", params={"session": sid, "max_ticks": 120})
    events = parse_sse(r.text)
    alerts = [e for e in events if e.get("event") == "alert"]
    assert alerts, "no alert event within 120 ticks"
    a = alerts[0]
    assert "id" in a and a["data"]["type"] == "alert" and a["data"]["run_id"] == "12704:2026-11-20"
    ev = AlertEvent.model_validate(a["data"]["payload"])
    assert ev.kind == "eta_change" and ev.station == "BPP" and "now expected" in ev.body
    assert ev.unsubscribe_url.startswith("/api/v1/alerts/unsubscribe/")
    ids = [int(e["id"]) for e in events if "id" in e]
    assert ids == sorted(ids)                                     # shared ring-buffer ids
    hist = client.get("/api/v1/alerts", params={"session": sid}).json()
    assert hist[0]["alert_id"] == ev.alert_id


def test_sse_without_subscriptions_has_no_alerts(client):
    sid = _session(client)
    r = client.get("/api/v1/stream", params={"session": sid, "max_ticks": 5})
    assert not [e for e in parse_sse(r.text) if e.get("event") == "alert"]
