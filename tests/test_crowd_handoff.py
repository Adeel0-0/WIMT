"""Card C22: crowd reports (plausibility, privacy, rate limit, corroboration, retention) and
simulated cab/food handoff (times, deep link, signed webhook), plus the HTTP routes."""
from __future__ import annotations

import copy
import json
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from tle.api.app import create_app
from tle.rider.contract import CrowdReport, CrowdReportRequest, HandoffRequest, HandoffView
from tle.rider.crowd import CrowdService, RateLimited
from tle.rider.handoff import SIG_HEADER, SIM_NOTE, handoff, sign, uber_link, verify
from tle.serve.fake import FakeEngine

AT = datetime(2026, 11, 20, 6, 40, tzinfo=UTC)
RUN = "12622:2026-11-20"           # at AT: passed NDD, TDD; next EE
STALL = "12704:2026-11-20"         # stalls between BZA and TEL
STALL_AT = datetime(2026, 11, 20, 6, 25, tzinfo=UTC)
SECRET = "test-secret"


@pytest.fixture
def engine():
    return FakeEngine()


@pytest.fixture
def svc(engine):
    return CrowdService(engine, salt="test-salt")


def rep(reporter="alice", run=RUN, station="EE", kind="stopped", at=AT, note=None):
    return CrowdReportRequest(run_id=run, kind=kind, near_station=station, reporter=reporter,
                              note=note, at=at)


# ---------------------------------------------------------------- plausibility
def test_plausible_location_accepted(svc):
    for i, st in enumerate(["TDD", "EE", "BZA", "TEL"]):   # last passed + next 3
        r = svc.submit(rep(reporter=f"u{i}", station=st, kind="crowded"), AT)
        assert r.status in ("unverified", "corroborated"), (st, r)


@pytest.mark.parametrize("station", ["NDD", "BPP", "OGL"])
def test_implausible_location_rejected(svc, station):
    r = svc.submit(rep(station=station), AT)
    assert r.status == "rejected" and r.reason == "implausible location"
    assert len(svc) == 0                                    # rejected reports are not stored


def test_not_running_rejected(svc):
    r = svc.submit(rep(run="12077:2026-11-20", station="OGL"), AT)   # cancelled
    assert r.status == "rejected" and "not running" in r.reason
    r = svc.submit(rep(run="12863:2026-11-20", station="OGL",
                       at=datetime(2026, 11, 20, 1, 0, tzinfo=UTC)), AT)
    assert r.status == "rejected" and "not_started" in r.reason


def test_unknown_run_is_keyerror(svc):
    with pytest.raises(KeyError):
        svc.submit(rep(run="99999:2026-11-20"), AT)


# ---------------------------------------------------------------- privacy
def test_reporter_only_stored_as_salted_hash(engine):
    raw = "device-1234-secret-id"
    a, b = CrowdService(engine, salt="s1"), CrowdService(engine, salt="s2")
    out = a.submit(rep(reporter=raw, note="near the bridge"), AT)
    b.submit(rep(reporter=raw), AT)
    dumped = json.dumps(out.model_dump(mode="json"))
    assert raw not in dumped and "bridge" not in dumped
    for rec in a._recs:
        assert raw not in json.dumps(vars(rec), default=str)
        assert rec.reporter_hash == a.hash_reporter(raw) != raw
    assert a.hash_reporter(raw) != b.hash_reporter(raw)        # salt matters
    assert len(a.hash_reporter(raw)) == 32


def test_salt_from_env(engine, monkeypatch):
    monkeypatch.setenv("TLE_SALT", "env-salt")
    assert CrowdService(engine).hash_reporter("x") == CrowdService(engine, salt="env-salt").hash_reporter("x")


# ---------------------------------------------------------------- rate limit + dedupe
def test_rate_limit_and_dedupe(svc):
    first = svc.submit(rep(), AT)
    # exact repeat within 15 min -> same report back, not a new one
    again = svc.submit(rep(at=AT + timedelta(minutes=2)), AT)
    assert again.report_id == first.report_id and len(svc) == 1
    # different kind on the same run within 5 min -> 429
    with pytest.raises(RateLimited) as ei:
        svc.submit(rep(kind="crowded", at=AT + timedelta(minutes=3)), AT)
    assert 0 < ei.value.retry_after_s <= 120
    # another run is fine; same run after 5 min is fine
    svc.submit(rep(run="67265:2026-11-20", station="TDD", at=AT + timedelta(minutes=3)), AT)
    ok = svc.submit(rep(kind="crowded", at=AT + timedelta(minutes=6)), AT)
    assert ok.status != "rejected" and len(svc) == 3


# ---------------------------------------------------------------- corroboration
def test_two_reporters_adjacent_stations_corroborate(svc):
    a = svc.submit(rep(reporter="alice", station="EE"), AT)
    assert a.status == "unverified" and a.n_reporters == 1
    b = svc.submit(rep(reporter="bob", station="BZA", at=AT + timedelta(minutes=10)), AT)
    assert b.status == "corroborated" and b.n_reporters == 2
    rows = svc.recent(None, AT + timedelta(minutes=10))
    assert {r.report_id: r.status for r in rows} == {a.report_id: "corroborated",
                                                     b.report_id: "corroborated"}
    assert all("2 independent reporters" in r.reason for r in rows)


def test_no_corroboration_same_reporter_far_station_or_late(svc):
    svc.submit(rep(reporter="alice", station="TDD"), AT)
    # same reporter again (after rate limit) does not corroborate itself
    assert svc.submit(rep(reporter="alice", station="EE", at=AT + timedelta(minutes=6)), AT).status == "unverified"
    # different kind does not corroborate
    assert svc.submit(rep(reporter="bob", station="EE", kind="crowded"), AT).status == "unverified"
    # two stations apart (TDD vs BZA) does not corroborate
    assert svc.submit(rep(reporter="carol", station="BZA", kind="moving_slowly"), AT).status == "unverified"
    # > 15 min apart does not corroborate
    svc2 = CrowdService(FakeEngine(), salt="x")
    svc2.submit(rep(reporter="a", station="EE", kind="crowded"), AT)
    assert svc2.submit(rep(reporter="b", station="EE", kind="crowded",
                           at=AT + timedelta(minutes=16)), AT).status == "unverified"


def test_official_observation_confirms_stopped_report(svc):
    r = svc.submit(rep(run=STALL, station="BZA", at=STALL_AT), STALL_AT)
    assert r.status == "unverified"
    # before the train reaches TEL: still unverified
    mid = svc.recent(None, datetime(2026, 11, 20, 7, 0, tzinfo=UTC))
    assert mid[0].status == "unverified"
    # TEL arrival (07:35) is far later than the TEL window at report time -> confirmed
    later = svc.recent(None, datetime(2026, 11, 20, 8, 5, tzinfo=UTC))
    assert later[0].status == "corroborated" and "official arrival at TEL" in later[0].reason


def test_on_time_arrival_does_not_confirm(svc):
    svc.submit(rep(station="EE"), AT)                   # EE window hi 06:48, actual 06:43
    rows = svc.recent(None, AT + timedelta(minutes=30))
    assert rows[0].status == "unverified" and "within the forecast window" in rows[0].reason


def test_reports_never_touch_the_engine(svc, engine):
    before = engine.run_view(RUN, AT + timedelta(minutes=20)).model_dump_json()
    svc.submit(rep(reporter="a"), AT)
    svc.submit(rep(reporter="b", station="BZA"), AT)
    svc.recent(None, AT + timedelta(minutes=20))
    assert engine.run_view(RUN, AT + timedelta(minutes=20)).model_dump_json() == before


# ---------------------------------------------------------------- retention + recent
def test_retention_seven_days(svc):
    old_at = datetime(2026, 11, 10, 6, 40, tzinfo=UTC)
    svc.submit(rep(run="12622:2026-11-10", at=old_at), old_at)
    assert len(svc) == 1
    assert svc.recent(None, old_at + timedelta(days=6, hours=23), window_min=7 * 24 * 60)
    svc.recent(None, old_at + timedelta(days=7, minutes=1))
    assert len(svc) == 0


def test_recent_filters_stations_and_future(svc):
    svc.submit(rep(reporter="a", station="EE"), AT)
    svc.submit(rep(reporter="b", station="TEL", kind="crowded", at=AT + timedelta(minutes=5)), AT)
    assert [r.near_station for r in svc.recent(["TEL"], AT + timedelta(minutes=5))] == ["TEL"]
    assert [r.near_station for r in svc.recent(None, AT + timedelta(minutes=1))] == ["EE"]  # as-of


# ---------------------------------------------------------------- handoff
def _stop(engine, run, station, at):
    return next(s for s in engine.run_view(run, at).stops if s.station == station)


def test_cab_handoff_time_and_link(engine):
    v = handoff(engine, HandoffRequest(run_id=RUN, station="BZA", kind="cab"), AT, secret=SECRET)
    fc = _stop(engine, RUN, "BZA", AT).forecast
    assert v.window == (fc.window.lo, fc.window.hi)
    assert v.suggested_time == max(fc.window.hi, fc.eta) + timedelta(minutes=10)
    assert v.simulated and SIM_NOTE in v.note
    q = parse_qs(urlsplit(v.deep_link).query)
    assert v.deep_link.startswith("https://m.uber.com/ul/?action=setPickup&")
    assert q["pickup[nickname]"] == ["Vijayawada Junction (BZA)"]
    assert q["pickup[formatted_address]"] == ["Vijayawada Junction railway station, India"]
    assert " " not in v.deep_link and "key" not in v.deep_link.lower()
    wh = v.simulated_webhook
    assert wh["body"]["event"] == "handoff.cab_pickup_suggested" and wh["body"]["simulated"] is True
    assert wh["body"]["window"]["hi"] == fc.window.hi.isoformat()
    assert verify(wh["body"], wh["headers"][SIG_HEADER], SECRET)


def test_deep_link_url_encoding():
    link = uber_link("XYZ&evil=1 #")
    assert "&evil=1" not in link and "%26evil%3D1%20%23" in link
    assert parse_qs(urlsplit(link).query)["pickup[nickname]"] == ["XYZ&evil=1 # (XYZ&evil=1 #)"]


def test_food_handoff_short_dwell(engine):
    v = handoff(engine, HandoffRequest(run_id=RUN, station="BZA", kind="food"), AT, secret=SECRET)
    fc = _stop(engine, RUN, "BZA", AT).forecast
    assert v.suggested_time == fc.eta and v.deep_link is None
    assert "Short halt: only 2 min" in v.note and "IRCTC eCatering" in v.note and SIM_NOTE in v.note
    assert v.simulated_webhook["body"]["event"] == "handoff.food_delivery_suggested"
    assert v.simulated_webhook["body"]["scheduled_dwell_min"] == 2.0


def test_food_handoff_long_dwell(engine):
    class LongDwell(FakeEngine):
        def run_view(self, run_id, at):
            rv = super().run_view(run_id, at)
            for s in rv.stops:
                s.sched_dep = s.sched_arr + timedelta(minutes=10)
            return rv
    v = handoff(LongDwell(), HandoffRequest(run_id=RUN, station="BZA", kind="food"), AT)
    assert "Short halt" not in v.note and "Scheduled halt 10 min" in v.note


def test_handoff_errors_and_arrived(engine):
    with pytest.raises(ValueError):
        handoff(engine, HandoffRequest(run_id="12077:2026-11-20", station="BZA", kind="cab"), AT)
    with pytest.raises(KeyError):
        handoff(engine, HandoffRequest(run_id=RUN, station="XXX", kind="cab"), AT)
    v = handoff(engine, HandoffRequest(run_id=RUN, station="TDD", kind="cab"), AT)  # already arrived
    actual = _stop(engine, RUN, "TDD", AT).actual_arr
    assert v.suggested_time == actual + timedelta(minutes=10) and v.window is None
    assert v.simulated_webhook["body"]["basis"] == "reported_arrival"


def test_signature_round_trip_and_tamper():
    body = {"event": "handoff.cab_pickup_suggested", "station": "BZA", "suggested_time": "x"}
    sig = sign(body, SECRET)
    assert sig.startswith("sha256=") and verify(body, sig, SECRET)
    assert verify(dict(reversed(list(body.items()))), sig, SECRET)        # key order irrelevant
    tampered = {**body, "station": "TEL"}
    assert not verify(tampered, sig, SECRET)
    assert not verify(body, sig, "other-secret")
    assert not verify(body, None, SECRET) and not verify(body, "sha256=00", SECRET)


# ---------------------------------------------------------------- routes
@pytest.fixture
def client():
    with TestClient(create_app(engine=FakeEngine(), tick_s=0.02, heartbeat_s=0.05)) as c:
        yield c


ISO = AT.isoformat().replace("+00:00", "Z")


def test_routes_crowd(client):
    body = {"run_id": RUN, "kind": "stopped", "near_station": "EE", "reporter": "raw-id-77"}
    r = client.post(f"/api/v1/crowd/reports?at={ISO}", json=body)
    assert r.status_code == 200, r.text
    CrowdReport.model_validate(r.json())
    assert "raw-id-77" not in r.text and r.json()["status"] == "unverified"
    r = client.post(f"/api/v1/crowd/reports?at={ISO}", json={**body, "kind": "crowded"})
    assert r.status_code == 429 and "Retry-After" in r.headers
    r = client.post(f"/api/v1/crowd/reports?at={ISO}",
                    json={**body, "reporter": "other", "near_station": "BZA"})
    assert r.json()["status"] == "corroborated"
    r = client.post(f"/api/v1/crowd/reports?at={ISO}",
                    json={**body, "reporter": "x", "near_station": "OGL"})
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    assert client.post(f"/api/v1/crowd/reports?at={ISO}", json={**body, "run_id": "1:2026-11-20"}).status_code == 404
    assert client.post("/api/v1/crowd/reports", json=body).status_code == 422          # no time
    rows = client.get(f"/api/v1/crowd/reports?at={ISO}&stations=EE,BZA").json()
    assert len(rows) == 2 and all(x["status"] == "corroborated" for x in rows)
    assert "raw-id-77" not in json.dumps(rows)


def test_routes_session_clock(client):
    sid = client.post("/api/v1/replay/sessions", json={"start": ISO, "paused": True}).json()["session_id"]
    r = client.post("/api/v1/crowd/reports",
                    json={"run_id": RUN, "near_station": "EE", "reporter": "s", "session": sid})
    assert r.status_code == 200 and r.json()["reported_at"].startswith("2026-11-20T06:40")
    assert len(client.get(f"/api/v1/crowd/reports?session={sid}").json()) == 1
    r = client.post("/api/v1/handoff", json={"run_id": RUN, "station": "BZA", "kind": "food", "session": sid})
    assert r.status_code == 200 and HandoffView.model_validate(r.json()).deep_link is None
    assert client.post("/api/v1/crowd/reports",
                       json={"run_id": RUN, "near_station": "EE", "reporter": "s",
                             "session": "nope"}).status_code == 404


def test_routes_handoff_and_mock_partner(client):
    r = client.post("/api/v1/handoff", json={"run_id": RUN, "station": "BZA", "kind": "cab", "at": ISO})
    assert r.status_code == 200, r.text
    v = r.json()
    assert v["simulated"] is True and v["deep_link"].startswith("https://m.uber.com/ul/")
    wh = v["simulated_webhook"]
    ok = client.post("/api/v1/handoff/mock-partner", json=wh).json()
    assert ok["received"] is True and ok["verified"] is True
    bad = copy.deepcopy(wh)
    bad["body"]["suggested_time"] = "2026-11-20T00:00:00+00:00"
    assert client.post("/api/v1/handoff/mock-partner", json=bad).json()["verified"] is False
    assert client.post("/api/v1/handoff", json={"run_id": "12077:2026-11-20", "station": "BZA",
                                                "kind": "cab", "at": ISO}).status_code == 422
    assert client.post("/api/v1/handoff", json={"run_id": RUN, "station": "ZZZ",
                                                "kind": "cab", "at": ISO}).status_code == 404
