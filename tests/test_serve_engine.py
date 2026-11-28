"""C15: LakeEngine on a synthetic lake with a tiny LightGBM (no real model needed)."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from tests.test_features import SRC, LakeBuilder, run_a, run_b, run_c
from tests.test_models import make_examples
from tle.features import contract as FC
from tle.features.build import build_examples
from tle.features.hist import Hist, fit_hist
from tle.models.calibrate import ConformalCalibrator
from tle.models.lgbm_q import LgbmQuantile
from tle.models.order import monotone
from tle.models.registry import save_model_card
from tle.serve import contract as SC
from tle.serve.engine import LakeEngine, parse_fc_id

UTC = timezone.utc
D0, D1, D2 = date(2026, 10, 9), date(2026, 10, 10), date(2026, 10, 11)
LAG = FC.LAG
STATIONS = ["S1", "S2", "S3", "S4"]


def t(d: date, hh: int, mm: int) -> datetime:
    return datetime(d.year, d.month, d.day, hh, mm, tzinfo=UTC)


def populate(lb: LakeBuilder) -> dict[str, str]:
    r = {"a": run_a(lb), "b": run_b(lb), "c": run_c(lb)}
    r["pc"] = run_a(lb, train="400")
    lb.exception(r["pc"], D1, "partially_cancelled")
    r["cx"] = run_a(lb, train="700")
    lb.exception(r["cx"], D1, "cancelled")
    # one report, then silence (freshness ladder)
    r["quiet"] = lb.run("500", D1, [("T1", None, t(D1, 10, 0)), ("T2", t(D1, 12, 0), t(D1, 12, 2)),
                                    ("T3", t(D1, 12, 30), None)],
                        [(1, "DEP", t(D1, 10, 5), 5, True)])
    # short hops, report goes stale -> ETAs pass `at` without an arrival (overdue)
    r["od"] = lb.run("600", D1, [("U1", None, t(D1, 10, 0)), ("U2", t(D1, 10, 10), t(D1, 10, 11)),
                                 ("U3", t(D1, 10, 20), t(D1, 10, 21)), ("U4", t(D1, 10, 40), None)],
                     [(1, "DEP", t(D1, 10, 2), 2, True)])
    r["d2"] = run_a(lb, d=D2, s3_delay=30)
    return r


def write_model(md: Path) -> Path:
    tr, ca = make_examples(6_000, seed=1), make_examples(3_000, seed=2)
    m = LgbmQuantile(features=FC.FEATURES_V2, n_estimators=40, learning_rate=0.1, num_leaves=15,
                     min_data_in_leaf=30).fit(tr)
    m.save(md)
    cal = ConformalCalibrator(strata=("horizon_bucket", "freshness"), min_n=50)
    cal.fit(ca, monotone(ca, m.predict(ca)))
    cal.save(md / "calib.json")
    save_model_card(md, {"version": "tiny_v2", "features_version": "2",
                         "split_dates": {"test": [str(D1), str(D2)]}})
    return md


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    root = tmp_path_factory.mktemp("serve")
    lb = LakeBuilder()
    runs = populate(lb)
    lake = lb.write(root / "lake")
    hist = fit_hist(lake, SRC, (D1, D1))
    hist.save(lake / "features" / "v=2" / "_hist")
    md = write_model(root / "model")
    eng = LakeEngine(lake, source=SRC, model_dir=md, days=(D1, D2), ledger_root=root / "out", log=None)
    return {"root": root, "lake": lake, "runs": runs, "md": md, "eng": eng, "lb": lb}


# --------------------------------------------------------------------------------- tests
def test_run_view_shape_and_contract(env):
    eng, rid = env["eng"], env["runs"]["a"]
    rv = eng.run_view(rid, t(D1, 10, 50))
    assert rv.status == "running" and rv.tier == "FRESH"
    assert rv.evidence.event == "DEP" and rv.evidence.station == "S2" and rv.evidence.delay_min == 12
    assert [s.status for s in rv.stops] == ["passed", "passed", "next", "upcoming"]
    assert rv.stops[1].actual_dep == t(D1, 10, 44) and rv.stops[2].actual_arr is None  # S3 ARR not reported
    for s in rv.stops[2:]:
        fc = s.forecast
        assert fc.eta is not None and fc.window.lo <= fc.eta <= fc.window.hi
        assert run_id_of(fc.fc_id) == rid and fc.fc_id.split("|")[1] == str(s.seq)
        assert any(r.startswith("Left S2 12 min late at") for r in fc.reasons)
    json.loads(rv.model_dump_json())   # serialisable


def run_id_of(fc_id: str) -> str:
    return parse_fc_id(fc_id)[0]


def test_tier_transitions_with_age_and_dark_has_no_eta(env):
    eng, rid = env["eng"], env["runs"]["quiet"]
    exp = {7: "FRESH", 30: "AGING", 55: "STALE", 70: "DARK"}
    for m, tier in exp.items():
        rv = eng.run_view(rid, t(D1, 10, 5) + timedelta(minutes=m))
        assert rv.tier == tier, m
        fcs = [s.forecast for s in rv.stops if s.forecast]
        assert fcs and all(f.tier == tier for f in fcs)
        if tier == "DARK":
            assert all(f.eta is None and f.window is None and f.carry_forward is not None for f in fcs)
        else:
            assert all(f.eta is not None for f in fcs)
        if tier in ("AGING", "STALE"):
            assert any(r.startswith("Last report") for r in fcs[0].reasons)
    assert eng.run_view(rid, t(D1, 10, 6)).status == "not_started"   # report not usable before +LAG


def test_point_in_time_no_future_observation_matters(env, tmp_path):
    at = t(D1, 10, 50)
    cut = at - LAG
    lb2 = LakeBuilder()
    populate(lb2)
    lb2.obs = [o for o in lb2.obs if o["occurred_at"] <= cut]
    lb2.act = []                                   # hindsight table: must not matter either
    lake2 = lb2.write(tmp_path / "lake2")
    hist_dir = env["lake"] / "features" / "v=2" / "_hist"
    e1 = env["eng"]
    e2 = LakeEngine(lake2, source=SRC, model_dir=env["md"], days=(D1, D2), hist_dir=hist_dir,
                    ledger_root=tmp_path / "out", log=None)
    for rid in env["runs"].values():
        assert e1.run_view(rid, at).model_dump() == e2.run_view(rid, at).model_dump(), rid
        for s in e1.run_view(rid, at).stops:
            assert e1.stop_history(rid, s.seq, at) == e2.stop_history(rid, s.seq, at)
    assert e1.corridor_runs(STATIONS, at) == e2.corridor_runs(STATIONS, at)
    assert e1.station_board("S3", at) == e2.station_board("S3", at)


def test_monotone_etas(env):
    eng = env["eng"]
    for rid in env["runs"].values():
        for at in (t(D1, 2, 33), t(D1, 8, 10), t(D1, 10, 50), t(D1, 11, 20)):
            etas = [s.forecast.eta for s in eng.run_view(rid, at).stops if s.forecast and s.forecast.eta]
            assert etas == sorted(etas), (rid, at)


def test_overdue_calls_policy(env, monkeypatch):
    import tle.serve.policy as policy
    calls = []
    real = policy.overdue_policy

    def spy(fc, now):
        calls.append((fc.fc_id, now))
        return real(fc, now)

    monkeypatch.setattr(policy, "overdue_policy", spy)
    eng, rid = env["eng"], env["runs"]["od"]
    at = t(D1, 10, 50)               # last report 10:02 (48 min, STALE); U2/U3 scheduled 10:10/10:20
    rv = eng.run_view(rid, at)
    od = [s.forecast for s in rv.stops if s.forecast and s.forecast.overdue]
    assert calls and od
    assert {f.fc_id for f in od} == {c[0] for c in calls}
    # policy: hold the ETA, say it is unconfirmed (wording changes after 30 min overdue)
    assert all(any(r.startswith(("Awaiting arrival confirmation", "Arrival not confirmed"))
                   for r in f.reasons) for f in od)
    assert all(f.window is None or f.window.hi >= at for f in od)


def test_exception_run_has_no_eta(env):
    rv = env["eng"].run_view(env["runs"]["cx"], t(D1, 10, 50))
    assert rv.status == "cancelled" and rv.tier == "EXCEPTION"
    fcs = [s.forecast for s in rv.stops if s.forecast]
    assert fcs and all(f.tier == "EXCEPTION" and f.eta is None for f in fcs)


def test_feature_parity_builder_vs_engine(env):
    eng = env["eng"]
    hist = Hist.load(env["lake"] / "features" / "v=2" / "_hist")
    ex = build_examples(env["lake"], SRC, dates=(D0, D2), hist=hist)
    feats = list(FC.OWN_FEATURES_V2) + ["category"]
    keys = ["run_id", "issue_seq", "issue_event", "issue_at", "target_seq"]
    compared = 0
    for (rid, iat), g in ex.group_by(["run_id", "issue_at"], maintain_order=True):
        f = eng.features_at(rid, iat)
        if f.height == 0:
            continue
        f = f.join(g.select(keys), on=keys, how="semi")
        if f.height != g.height:   # engine evidence differs only on availability ties
            continue
        a = g.select(keys + feats).sort(keys)
        b = f.select(keys + feats).with_columns(pl.col(c).cast(t_) for c, t_ in FC.EXAMPLE_SCHEMA.items()
                                                 if c in keys + feats).sort(keys)
        assert a.equals(b, null_equal=True), (rid, iat)
        compared += g.height
    assert compared >= 0.9 * ex.height and compared > 20


def test_explain_round_trip_and_contributions(env):
    eng, rid = env["eng"], env["runs"]["a"]
    at = t(D1, 10, 50)
    rv = eng.run_view(rid, at)
    fc = rv.stops[2].forecast
    ev = eng.explain(fc.fc_id)
    assert ev.fc_id == fc.fc_id and ev.run_id == rid and ev.seq == rv.stops[2].seq
    assert 0 < len(ev.contributions) <= 8
    assert any(c.startswith("New report: Left S2") for c in ev.changed)
    assert any("Delay up 2 min" in c for c in ev.changed)       # 10 -> 12
    # contributions + bias reproduce the raw q50 prediction
    f = eng.features_at(rid, at).filter(pl.col("target_seq") == rv.stops[2].seq)
    C, _ = eng.issuer.contributions(f)
    raw = eng.issuer.model.boosters["q50"].predict(eng.issuer.model._matrix(f))
    assert np.allclose(C.sum(axis=1), raw, atol=1e-6)
    with pytest.raises(KeyError):
        eng.explain("nope")
    with pytest.raises(KeyError):
        eng.explain(f"{rid}|99|{int(at.timestamp() * 1000)}")


def test_stop_history_points(env):
    eng, rid = env["eng"], env["runs"]["a"]
    at = t(D1, 10, 50)
    h = eng.stop_history(rid, 4, at)
    issued = [f.issued_at for f in h]
    # evidence S1 DEP 10:05, S2 ARR 10:40, S2 DEP 10:44 (+LAG) and `at`
    assert issued == [t(D1, 10, 7), t(D1, 10, 42), t(D1, 10, 46), at]
    assert h[-1].fc_id == eng.run_view(rid, at).stops[3].forecast.fc_id


def test_corridor_layout_and_positions(env):
    eng = env["eng"]
    lay = eng.corridor(STATIONS)
    offs = [c.offset_min for c in lay]
    assert offs[0] == 0 and offs == sorted(offs) and len(set(offs)) == 4
    lo, hi = offs[0], offs[-1]
    for m in range(0, 120, 7):
        at = t(D1, 10, 0) + timedelta(minutes=m)
        for r in eng.corridor_runs(STATIONS, at):
            assert lo <= r.position <= hi and r.position_inferred
            assert r.direction == "down"
    rs = {r.run_id: r for r in eng.corridor_runs(STATIONS, t(D1, 10, 50))}
    a = rs[env["runs"]["a"]]
    assert a.from_station == "S2" and a.to_station == "S3" and offs[1] < a.position < offs[2]
    assert a.delay_min == 12 and a.tier == "FRESH" and a.next_eta is not None
    assert env["runs"]["cx"] not in rs


def test_board_find_replay_ledger_and_errors(env):
    eng = env["eng"]
    at = t(D1, 10, 50)
    board = eng.station_board("S3", at, 60)
    assert {b.train_no for b in board} >= {"100", "400", "700"}
    assert all(b.sched_arr is not None for b in board)
    assert eng.find_run("100", D1) == env["runs"]["a"] and eng.find_run("999", D1) is None
    info = eng.replay_info()
    assert info.first_day == D1 and info.last_day == D2
    n = len(eng.ledger)
    eng.run_view(env["runs"]["a"], at)
    assert len(eng.ledger) == n                      # dedupe by fc_id
    files = eng.flush_ledger()
    assert files and pl.read_parquet(files).height > 0
    with pytest.raises(KeyError):
        eng.run_view("nope", at)
    with pytest.raises(KeyError):
        eng.station_board("XX", at)
    with pytest.raises(ValueError):
        eng.run_view(env["runs"]["a"], datetime(2030, 1, 1, tzinfo=UTC))
    with pytest.raises(ValueError):
        eng.hold(STATIONS, at, env["runs"]["a"], "ZZ", 10)


def test_hold_wraps_propagation(env):
    eng = env["eng"]
    at = t(D1, 10, 50)
    rows = eng.hold(STATIONS, at, env["runs"]["a"], "S3", 15)
    assert rows and all(r.hypothetical for r in rows)
    held = [r for r in rows if r.run_id == env["runs"]["a"] and r.station == "S3" and r.event == "DEP"]
    assert held and held[0].delta_min == pytest.approx(15)


def test_engine_matches_contract_protocol(env):
    eng = env["eng"]
    for name in ("replay_info", "corridor", "corridor_runs", "find_run", "run_view", "stop_history",
                 "station_board", "explain", "hold"):
        assert callable(getattr(eng, name))
    assert isinstance(eng.corridor(STATIONS)[0], SC.CorridorStation)
