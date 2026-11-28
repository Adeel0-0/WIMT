"""C19: connection engine, paired history, /connections routes."""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from tests.test_features import LakeBuilder
from tle.api.app import create_app
from tle.rider import paired as P
from tle.rider.connection import assess, backups, candidates
from tle.rider.contract import Backup, ConnectionRequest, ConnectionView
from tle.serve.contract import BoardRow, Evidence, RunView, StopForecast, StopView, Window
from tle.serve.fake import DEFAULT_START, FakeEngine

AT = datetime(2026, 11, 20, 15, 0, tzinfo=UTC)
D = date(2026, 11, 20)


def T(m: float) -> datetime:
    """AT + m minutes."""
    return AT + timedelta(minutes=m)


def fc(eta, lo=None, hi=None, tier="FRESH") -> StopForecast:
    return StopForecast(fc_id="x|1|0", issued_at=AT, tier=tier, eta=eta,
                        window=Window(lo=lo, hi=hi) if lo is not None else None, carry_forward=eta)


def run(rid, stops, status="running", tier="FRESH", ev_at=None) -> RunView:
    """stops: (station, sched_arr, sched_dep, actual_arr, actual_dep, forecast)."""
    views, nxt = [], False
    for i, (stn, sa, sd, aa, ad, f) in enumerate(stops, start=1):
        passed = aa is not None or ad is not None
        st = "passed" if passed else ("upcoming" if nxt else "next")
        nxt = nxt or not passed
        views.append(StopView(seq=i, station=stn, sched_arr=sa, sched_dep=sd, actual_arr=aa, actual_dep=ad,
                              status=st, forecast=f))
    ev = None
    if status not in ("not_started", "cancelled"):
        ev = Evidence(event="DEP", station=stops[0][0], seq=1, at=ev_at or T(-5), age_min=5, delay_min=0)
    return RunView(run_id=rid, train_no=rid.split(":")[0], service_date=D, as_of=AT, status=status,
                   tier=tier, evidence=ev, stops=views)


class StubEngine:
    """Hand-made RunViews; station_board lists every run (generic backups path)."""

    def __init__(self, *runs: RunView):
        self.runs = {r.run_id: r for r in runs}

    def run_view(self, run_id, at):
        if run_id not in self.runs:
            raise KeyError(run_id)
        return self.runs[run_id]

    def station_board(self, station, at, window_min=120):
        if not any(s.station == station for r in self.runs.values() for s in r.stops):
            raise KeyError(station)
        return [BoardRow(run_id=r.run_id, train_no=r.train_no, sched_arr=None) for r in self.runs.values()]


def inbound(f=None, aa=None, rid="100:2026-11-20", **kw):
    return run(rid, [("A", None, T(-60), None, T(-58), None),
                     ("HUB", T(30), T(32), aa, None, f), ("Z", T(90), None, None, None, None)], **kw)


def outbound(f=None, aa=None, ad=None, rid="200:2026-11-20", sa=40, sd=45, **kw):
    return run(rid, [("B", None, T(-20), None, T(-19), None),
                     ("HUB", T(sa), T(sd), aa, ad, f),
                     ("N1", T(80), T(81), None, None, None), ("N2", T(100), T(101), None, None, None),
                     ("N3", T(120), T(121), None, None, None), ("N4", T(140), None, None, None, None)], **kw)


def req(walk=10.0, i="100:2026-11-20", o="200:2026-11-20"):
    return ConnectionRequest(inbound_run_id=i, outbound_run_id=o, station="HUB", walk_min=walk)


# ------------------------------------------------------------------ margins + label
def test_margins_and_label_math():
    # inbound window 30..40, outbound arrival window 38..44, dwell 5 (sched 40/45)
    e = StubEngine(inbound(fc(T(34), T(30), T(40))), outbound(fc(T(41), T(38), T(44))))
    v = assess(e, req(), AT, paired=None)
    # dep_lo = max(45, 38+1) = 45 ; dep_hi = max(45, 44+5) = 49
    assert v.outbound_dep_lo == T(45) and v.outbound_dep_hi == T(49)
    assert v.margin_worst_min == pytest.approx(45 - 40 - 10)     # -5
    assert v.margin_best_min == pytest.approx(49 - 30 - 10)      # 9
    assert v.label == "at_risk" and v.basis == "margins" and v.paired_success_rate is None
    assert v.tier == "FRESH" and v.inbound is not None
    assert "IST" in v.explanation and "-5" in v.explanation
    # a longer gap is comfortable; worse tier propagates
    e2 = StubEngine(inbound(fc(T(10), T(5), T(12), tier="AGING")), outbound(fc(T(41), T(38), T(44))))
    v2 = assess(e2, req(walk=5), AT, paired=None)
    assert v2.margin_worst_min == pytest.approx(45 - 12 - 5) and v2.label == "comfortable"
    assert v2.tier == "AGING"
    ConnectionView.model_validate(v2.model_dump())


def test_inbound_window_clamped_to_now_and_point_eta_without_window():
    e = StubEngine(inbound(fc(T(-3))), outbound(fc(T(41), T(38), T(44))))   # overdue-ish eta in the past
    v = assess(e, req(), AT, paired=None)
    assert v.margin_best_min == pytest.approx(49 - 0 - 10)                # arrival >= now
    assert v.margin_worst_min == pytest.approx(45 - 0 - 10)


def test_already_arrived_and_departed():
    # inbound arrived at T(-10), outbound departed at T(-2): decided by actuals, even if DARK elsewhere
    e = StubEngine(inbound(aa=T(-10), tier="DARK"), outbound(aa=T(-6), ad=T(-2), tier="DARK"))
    v = assess(e, req(walk=5), AT, paired=None)
    assert v.outbound_dep_lo == v.outbound_dep_hi == T(-2)
    assert v.margin_worst_min == v.margin_best_min == pytest.approx(-2 + 10 - 5)
    assert v.label == "tight" and v.inbound is None
    # outbound already gone, inbound still to come -> missed
    e = StubEngine(inbound(fc(T(5), T(2), T(8))), outbound(aa=T(-6), ad=T(-2)))
    v = assess(e, req(), AT, paired=None)
    assert v.label == "missed" and v.margin_best_min < 0
    # outbound gone, inbound DARK (no ETA) -> still missed (it has not arrived yet)
    e = StubEngine(inbound(fc(None, tier="DARK"), tier="DARK"), outbound(aa=T(-6), ad=T(-2)))
    assert assess(e, req(), AT, paired=None).label == "missed"
    # inbound arrived, outbound at the platform (arrived, not departed): window from its dwell
    e = StubEngine(inbound(aa=T(-10)), outbound(aa=T(-1), sa=-3, sd=2))
    v = assess(e, req(walk=5), AT, paired=None)
    assert v.outbound_dep_lo == T(2) and v.outbound_dep_hi == T(4)        # max(2, -1+1), max(2, -1+5)
    assert v.margin_worst_min == pytest.approx(2 + 10 - 5)


def test_dark_and_exception_are_unknown():
    e = StubEngine(inbound(fc(None, tier="DARK"), tier="DARK"), outbound(fc(T(41), T(38), T(44))))
    v = assess(e, req(), AT, paired=None)
    assert v.label == "unknown" and v.tier == "DARK" and v.margin_worst_min is None
    assert "no ETA" in v.explanation
    # a DARK forecast with a margin computed elsewhere is still unknown: outbound DARK
    e = StubEngine(inbound(fc(T(34), T(30), T(40))), outbound(fc(None, tier="DARK"), tier="DARK"))
    v = assess(e, req(), AT, paired=None)
    assert v.label == "unknown" and v.tier == "DARK"
    e = StubEngine(inbound(fc(T(34), T(30), T(40))), outbound(status="cancelled", tier="EXCEPTION"))
    v = assess(e, req(), AT, paired=None)
    assert v.label == "unknown" and v.tier == "EXCEPTION"


def test_origin_outbound_uses_history_or_schedule():
    org = run("300:2026-11-20", [("HUB", None, T(50), None, None, None), ("N1", T(80), None, None, None, None)],
              status="not_started", tier="DARK")
    e = StubEngine(inbound(fc(T(34), T(30), T(40))), org)
    v = assess(e, req(o="300:2026-11-20"), AT, paired=None)
    assert v.outbound_dep_lo == v.outbound_dep_hi == T(50)               # schedule point
    assert v.tier == "FRESH" and v.label == "tight"                       # not-started origin is not DARK

    class FakeHist:
        def dep_quantiles(self, t, s):
            return P.DepQuantiles(p10=-2.0, p90=12.0, n=20) if (t, s) == ("300", "HUB") else None

        def paired(self, *a, **k):
            return None

    v = assess(e, req(o="300:2026-11-20"), AT, paired=FakeHist())
    assert v.outbound_dep_lo == T(50) and v.outbound_dep_hi == T(62)      # max(sched, sched+p10)
    assert "20 past departures" in v.explanation


def test_backups_ordering_and_filter():
    later = lambda rid, dep, route: run(rid, [("C", None, T(0), None, None, None),
                                              ("HUB", T(dep - 2), T(dep), None, None, None)]
                                        + [(s, T(dep + 30 * (k + 1)), T(dep + 30 * (k + 1) + 1), None, None, None)
                                           for k, s in enumerate(route)])
    e = StubEngine(inbound(fc(T(34), T(30), T(40))), outbound(fc(T(41), T(38), T(44))),
                   later("501:2026-11-20", 120, ["N2", "X"]),
                   later("502:2026-11-20", 70, ["N1", "N2", "N3"]),
                   later("503:2026-11-20", 45, ["N1"]),          # leaves before arr_hi + walk (50)
                   later("504:2026-11-20", 90, ["Q", "R"]),       # does not reach N1..N3
                   later("505:2026-11-20", 260, ["N1"]),          # beyond 3 h
                   later("506:2026-11-20", 90, ["N3"]))
    v = assess(e, req(), AT, paired=None)
    assert [b.train_no for b in v.backups] == ["502", "506", "501"]
    assert v.backups[0].reaches == ["N1", "N2", "N3"] and v.backups[2].reaches == ["N2"]
    assert all(b.note.startswith("From the timetable") for b in v.backups)
    assert backups(e, "HUB", T(50), [], set(), AT) == []


def test_errors():
    e = StubEngine(inbound(fc(T(34), T(30), T(40))), outbound(fc(T(41), T(38), T(44))))
    with pytest.raises(KeyError):
        assess(e, req(o="999:2026-11-20"), AT, paired=None)
    with pytest.raises(ValueError):
        assess(e, ConnectionRequest(inbound_run_id="100:2026-11-20", outbound_run_id="200:2026-11-20",
                                    station="NOPE"), AT, paired=None)
    with pytest.raises(ValueError):
        assess(e, req(o="100:2026-11-20"), AT, paired=None)


# ------------------------------------------------------------------ paired history (synthetic lake)
TRAIN = (date(2026, 10, 1), date(2026, 10, 20))


def ts(d, hh, mm):
    return datetime(d.year, d.month, d.day, hh, mm, tzinfo=UTC)


def paired_lake(tmp_path, days=14, test_days=3):
    """Train 11 arrives HUB 10:00 sched; train 22 leaves HUB 10:30 sched. Day k: inbound +k*3 min
    late, outbound leaves on time + 2 min. With walk 10: success iff 3k + 10 <= 32 -> k <= 7."""
    lb = LakeBuilder()
    for k in range(days + test_days):
        d = TRAIN[0] + timedelta(days=k)
        arr = ts(d, 10, 0) + timedelta(minutes=3 * k)
        dep = ts(d, 10, 32)
        eligible = k != 1                                      # day 1: inbound arrival NOT reported
        lb.run("11", d, [("A", None, ts(d, 9, 0)), ("HUB", ts(d, 10, 0), ts(d, 10, 2)), ("Z", ts(d, 11, 0), None)],
               acts={2: (arr, 3 * k, eligible)})
        lb.run("22", d, [("HUB", None, ts(d, 10, 30)), ("Y", ts(d, 11, 30), None)])
        lb.act.append(dict(run_id=f"22:{d.isoformat()}", service_date=d, seq=1, station="HUB",
                           act_dep=dep, dep_delay_min=2, dep_reported=True, label_eligible=False))
    return lb.write(tmp_path / "lake")


def test_paired_history_on_synthetic_lake(tmp_path):
    lake = paired_lake(tmp_path)
    ph = P.PairedHistory.build(lake, "synth", (TRAIN[0], TRAIN[0] + timedelta(days=13)))
    assert ph is not None
    assert (lake / "ref" / "paired").exists()
    po = ph.paired("11", "22", "HUB", 0, 10.0)
    # 14 training days, day 1 dropped (arrival not reported) -> 13; successes k in {0,2..7} = 7
    assert po.n == 13 and po.successes == 7 and po.rate == pytest.approx(7 / 13)
    assert ph.paired("11", "22", "HUB", 1, 10.0).n == 12           # one-day offset pairs shift
    q = ph.dep_quantiles("22", "HUB")
    assert q.n == 14 and q.p10 == q.p90 == 2.0
    assert ph.dep_quantiles("11", "HUB") is None                    # no reported departures
    assert ph.paired("11", "99", "HUB", 0, 10.0) is None
    # cached reload gives the same answer; too few days -> None
    ph2 = P.PairedHistory.build(lake, "synth", (TRAIN[0], TRAIN[0] + timedelta(days=13)))
    assert ph2.paired("11", "22", "HUB", 0, 10.0) == po
    short = P.PairedHistory.build(lake, "synth", (TRAIN[0], TRAIN[0] + timedelta(days=8)))
    assert short.paired("11", "22", "HUB", 0, 10.0) is None          # 8 usable days < 10
    # assess with paired history -> basis paired_history
    e = StubEngine(inbound(fc(T(34), T(30), T(40)), rid="11:2026-11-20"),
                   outbound(fc(T(41), T(38), T(44)), rid="22:2026-11-20"))
    v = assess(e, req(i="11:2026-11-20", o="22:2026-11-20"), AT, paired=ph)
    assert v.basis == "paired_history" and v.paired_n == 13 and v.paired_success_rate == pytest.approx(0.538, abs=1e-3)
    assert "7 of 13 past days" in v.explanation


def test_paired_absent_lake_returns_none(tmp_path):
    assert P.PairedHistory.build(tmp_path / "nolake", "synth", TRAIN) is None
    assert P.for_engine(FakeEngine()) is None


# ------------------------------------------------------------------ routes (FakeEngine)
@pytest.fixture
def client():
    with TestClient(create_app(FakeEngine(), tick_s=0.02, heartbeat_s=0.05)) as c:
        yield c


def test_routes_assess_and_candidates(client):
    at = (DEFAULT_START + timedelta(minutes=30)).isoformat()
    body = {"inbound_run_id": "12622:2026-11-20", "outbound_run_id": "67265:2026-11-20",
            "station": "bza", "walk_min": 10, "at": at}
    r = client.post("/api/v1/connections/assess", json=body)
    assert r.status_code == 200, r.text
    v = ConnectionView.model_validate(r.json())
    assert v.station == "BZA" and v.basis == "margins" and v.label != "unknown"
    assert v.margin_worst_min is not None and v.margin_best_min >= v.margin_worst_min
    # session clock
    sid = client.post("/api/v1/replay/sessions", json={"start": at, "paused": True}).json()["session_id"]
    body2 = {k: v for k, v in body.items() if k != "at"}
    r2 = client.post(f"/api/v1/connections/assess?session={sid}", json=body2)
    assert r2.status_code == 200 and r2.json()["margin_worst_min"] == v.margin_worst_min
    r3 = client.post("/api/v1/connections/assess", json={**body2, "session": sid})
    assert r3.status_code == 200
    # errors
    assert client.post("/api/v1/connections/assess", json=body2).status_code == 422
    assert client.post("/api/v1/connections/assess", json={**body, "outbound_run_id": "99999:2026-11-20"}).status_code == 404
    assert client.post("/api/v1/connections/assess", json={**body, "station": "XYZ"}).status_code == 422
    assert client.post("/api/v1/connections/assess?session=nope", json=body2).status_code == 404
    # cancelled outbound -> unknown, EXCEPTION
    r4 = client.post("/api/v1/connections/assess", json={**body, "outbound_run_id": "12077:2026-11-20"})
    assert r4.status_code == 200 and r4.json()["label"] == "unknown" and r4.json()["tier"] == "EXCEPTION"
    # candidates
    r5 = client.get(f"/api/v1/connections/candidates?run_id={quote('12622:2026-11-20')}&station=BZA&at={quote(at)}")
    assert r5.status_code == 200, r5.text
    c = [Backup.model_validate(x) for x in r5.json()]
    assert c and all(b.run_id != "12622:2026-11-20" for b in c)
    assert [b.sched_dep for b in c] == sorted(b.sched_dep for b in c)
    assert client.get("/api/v1/connections/candidates?run_id=12622:2026-11-20&station=BZA").status_code == 422
    assert client.get(f"/api/v1/connections/candidates?run_id=nope&station=BZA&at={quote(at)}").status_code == 404


def test_candidates_function_fake():
    e = FakeEngine()
    at = DEFAULT_START + timedelta(minutes=30)
    c = candidates(e, "12622:2026-11-20", "BZA", at)
    assert {b.train_no for b in c} >= {"67265"}
    assert all(len(b.reaches) <= 3 for b in c)


# ------------------------------------------------------------------ default policy
def test_policy_paired_history_moves_label_one_step():
    from tle.rider.policy import classify_connection as c
    assert c(-15, 15) == "at_risk"
    assert c(-15, 15, paired_rate=0.92, paired_n=25) == "tight"        # strong history lifts
    assert c(-15, 15, paired_rate=0.92, paired_n=5) == "at_risk"       # too few days
    assert c(3, 20, paired_rate=0.4, paired_n=20) == "at_risk"         # weak history lowers
    assert c(12, 30, paired_rate=0.4, paired_n=20) == "tight"
    assert c(12, 30, paired_rate=0.99, paired_n=40) == "comfortable"   # never above margins' label
    assert c(-30, -2, paired_rate=0.99, paired_n=40) == "missed"       # never rescues missed
    assert c(None, 5) == "unknown"


def test_policy_alert_floor_and_hysteresis():
    from tle.rider.policy import alert_should_fire as f
    assert not f(None, 600, 10, 3)
    assert not f(600, 603, 1, 3)        # 3-min shift below the 5-min floor
    assert f(600, 606, 1, 2)
    assert not f(600, 620, 10, 1)       # needs two agreeing forecasts
    assert f(600, 620, 10, 2)
