"""C38: live scoring against next-day NTES actuals + current-champion scoreboard route.

Synthetic tmp lake + tmp ledger; no network."""
from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta

import polars as pl
import pytest

from tle.live.contract import SOURCE as LIVE
from tle.ops import live_score as L
from tle.serve.ledger import SCHEMA

D = date(2026, 11, 27)
T0 = datetime(2026, 11, 27, 6, 0, tzinfo=UTC)
TS = pl.Datetime("ms", "UTC")


def _m(x: float) -> datetime:
    return T0 + timedelta(minutes=x)


def write_part(path, df):
    path.mkdir(parents=True, exist_ok=True)
    df.write_parquet(path / "part-0.parquet")


def make_lake(tmp_path, *, ledger_rows, actual_rows, sched_rows=None, live_obs=True, d=D):
    lake = tmp_path / "lake"
    sd = f"service_date={d.isoformat()}"
    if ledger_rows is not None:
        rows = [{"fc_id": f"{r['run_id']}|{r['seq']}|{r['issued_at'].timestamp()}|{i}", "service_date": d,
                 "station": "BZA", "overdue": False, "model": "lgbm_q_r20261127", "reasons": "",
                 "tier": "FRESH", "lo": None, "hi": None, **r} for i, r in enumerate(ledger_rows)]
        write_part(lake / "ledger" / sd, pl.DataFrame(rows, schema=SCHEMA))
    if actual_rows is not None:
        write_part(lake / "events" / "actual" / sd / "source=pjay_live", pl.DataFrame(actual_rows, schema={
            "run_id": pl.Utf8, "seq": pl.Int16, "station": pl.Utf8, "act_arr": TS, "act_dep": TS,
            "arr_reported": pl.Boolean, "dep_reported": pl.Boolean, "arr_delay_min": pl.Int32,
            "dep_delay_min": pl.Int32, "run_quality": pl.Float32, "label_eligible": pl.Boolean, "known_at": TS}))
    if sched_rows is not None:
        write_part(lake / "events" / "schedule_rev" / sd / "source=pjay_live",
                   pl.DataFrame(sched_rows, schema={"run_id": pl.Utf8, "seq": pl.Int16, "sched_arr": TS}))
    if live_obs:
        write_part(lake / "events" / "observation" / sd / f"source={LIVE}",
                   pl.DataFrame({"run_id": ["R1"], "seq": [1]}))
    return lake


def act(run, seq, at, *, eligible=True, reported=True):
    return {"run_id": run, "seq": seq, "station": "BZA", "act_arr": at, "act_dep": None,
            "arr_reported": reported, "dep_reported": False, "arr_delay_min": 0, "dep_delay_min": 0,
            "run_quality": 1.0, "label_eligible": eligible, "known_at": at}


def fc(run, seq, issued, eta, cf, *, lo=None, hi=None, tier="FRESH"):
    return {"run_id": run, "seq": seq, "issued_at": _m(issued), "eta": _m(eta) if eta is not None else None,
            "carry_forward": _m(cf) if cf is not None else None,
            "lo": _m(lo) if lo is not None else None, "hi": _m(hi) if hi is not None else None, "tier": tier}


# ------------------------------------------------------------------------------- join + metrics
def test_join_only_label_eligible_reported_and_same_rows(tmp_path):
    ledger = [
        fc("R1", 2, 0, 62, 70, lo=55, hi=65),            # actual 60: err +2, cf +10, inside
        fc("R1", 3, 0, 125, 110, lo=100, hi=120),        # actual 120: err +5, cf -10, inside (edge)
        fc("R2", 2, 0, 50, 40, lo=45, hi=48),            # not label-eligible -> dropped
        fc("R3", 2, 0, 50, 40),                          # arrival not reported -> dropped
        fc("R1", 4, 0, None, 30, tier="DARK"),           # no ETA -> counted, not scored
        fc("R1", 5, 90, 95, 95),                         # issued after arrival (80) -> dropped
        fc("R9", 2, 0, 10, 10),                          # no actual at all -> dropped
    ]
    actuals = [act("R1", 2, _m(60)), act("R1", 3, _m(120)), act("R2", 2, _m(50), eligible=False),
               act("R3", 2, _m(50), reported=False), act("R1", 4, _m(30)), act("R1", 5, _m(80))]
    lake = make_lake(tmp_path, ledger_rows=ledger, actual_rows=actuals)
    r = L.score_live_day(lake, D, out_dir=tmp_path / "live")
    assert r["status"] == "scored"
    c = r["counts"]
    assert c["matched_actual"] == 4 and c["issued_after_arrival_dropped"] == 1 and c["no_eta"] == 1
    assert c["scored"] == 2
    o = r["overall"]
    assert o["n"] == 2 and o["n_runs"] == 1
    assert o["mae_model"] == pytest.approx(3.5) and o["mae_cf"] == pytest.approx(10.0)
    assert o["bias_model"] == pytest.approx(3.5) and o["bias_cf"] == pytest.approx(0.0)
    assert o["within5_model"] == pytest.approx(1.0) and o["within5_cf"] == pytest.approx(0.0)
    assert o["coverage"] == pytest.approx(1.0) and o["n_window"] == 2
    assert o["vs_cf_pct"] == pytest.approx(-65.0)
    assert (tmp_path / "live" / f"{D}.json").exists() and (tmp_path / "live" / f"{D}.md").exists()


def test_carry_forward_on_identical_rows(tmp_path):
    # Model == carry-forward everywhere -> identical MAE, delta 0, on the same n.
    ledger = [fc("R1", s, 0, 30 + 10 * s, 30 + 10 * s) for s in range(2, 6)]
    actuals = [act("R1", s, _m(33 + 10 * s)) for s in range(2, 6)]
    lake = make_lake(tmp_path, ledger_rows=ledger, actual_rows=actuals)
    o = L.score_live_day(lake, D, out_dir=tmp_path / "live")["overall"]
    assert o["mae_model"] == o["mae_cf"] == pytest.approx(3.0) and o["delta"] == 0 and o["n"] == 4


def test_coverage_math(tmp_path):
    # 3 of 4 windowed rows contain the actual (one outside); one row has no window.
    ledger = [fc("R1", 2, 0, 60, 60, lo=50, hi=70), fc("R1", 3, 0, 60, 60, lo=59, hi=61),
              fc("R1", 4, 0, 60, 60, lo=40, hi=80), fc("R1", 5, 0, 60, 60, lo=61, hi=62),
              fc("R1", 6, 0, 60, 60)]
    actuals = [act("R1", s, _m(60)) for s in range(2, 7)]
    lake = make_lake(tmp_path, ledger_rows=ledger, actual_rows=actuals)
    o = L.score_live_day(lake, D, out_dir=tmp_path / "live")["overall"]
    assert o["n"] == 5 and o["n_window"] == 4
    assert o["coverage"] == pytest.approx(0.75)
    assert o["width_median"] == pytest.approx(11.0)     # widths 20, 2, 40, 1 -> median 11


def test_horizon_and_tier_buckets(tmp_path):
    # horizon = scheduled arrival - issued_at; no schedule row -> "unknown".
    ledger = [fc("R1", 2, 0, 12, 10, tier="FRESH"),      # sched 10 -> 0-15
              fc("R1", 3, 0, 42, 40, tier="AGING"),      # sched 40 -> 30-60
              fc("R1", 4, 0, 100, 95, tier="STALE"),     # sched 100 -> 90-180
              fc("R1", 5, 0, 200, 200, tier="AGING")]    # no schedule -> unknown
    actuals = [act("R1", 2, _m(11)), act("R1", 3, _m(41)), act("R1", 4, _m(101)), act("R1", 5, _m(201))]
    sched = [{"run_id": "R1", "seq": 2, "sched_arr": _m(10)}, {"run_id": "R1", "seq": 3, "sched_arr": _m(40)},
             {"run_id": "R1", "seq": 4, "sched_arr": _m(100)}]
    lake = make_lake(tmp_path, ledger_rows=ledger, actual_rows=actuals, sched_rows=sched)
    r = L.score_live_day(lake, D, out_dir=tmp_path / "live")
    hb = {g["horizon_bucket"]: g["n"] for g in r["by_horizon"]}
    assert hb == {"0-15": 1, "30-60": 1, "90-180": 1, "unknown": 1}
    assert [g["horizon_bucket"] for g in r["by_horizon"]] == ["0-15", "30-60", "90-180", "unknown"]
    tb = {g["tier"]: g["n"] for g in r["by_tier"]}
    assert tb == {"FRESH": 1, "AGING": 2, "STALE": 1}
    assert [g["tier"] for g in r["by_tier"]] == ["FRESH", "AGING", "STALE"]
    assert sum(g["n"] for g in r["by_tier_horizon"]) == 4
    aging = next(g for g in r["by_tier"] if g["tier"] == "AGING")
    assert aging["mae_model"] == pytest.approx(1.0) and aging["mae_cf"] == pytest.approx(1.0)


def test_empty_day_and_replay_only_dates(tmp_path):
    # No ledger at all -> clear "no live forecasts" result, files written, no error.
    lake = make_lake(tmp_path, ledger_rows=None, actual_rows=[act("R1", 2, _m(60))])
    r = L.score_live_day(lake, D, out_dir=tmp_path / "live")
    assert r["status"] == "no_live_forecasts" and "no live forecasts" in r["message"]
    assert r["overall"] is None
    s = json.loads((tmp_path / "live" / "summary.json").read_text())
    assert s["days_scored"] == 0 and s["pooled"] is None and s["note"] == "no live forecasts scored yet"
    # Ledger rows on a date without RailRadar observations are replay rows -> not live.
    lake2 = make_lake(tmp_path / "b", ledger_rows=[fc("R1", 2, 0, 60, 60)],
                      actual_rows=[act("R1", 2, _m(60))], live_obs=False)
    r2 = L.score_live_day(lake2, D, out_dir=tmp_path / "b" / "live")
    assert r2["status"] == "no_live_forecasts" and r2["counts"]["ledger_rows"] == 1
    # Live forecasts but actuals not yet published.
    lake3 = make_lake(tmp_path / "c", ledger_rows=[fc("R1", 2, 0, 60, 60)], actual_rows=None)
    assert L.score_live_day(lake3, D, out_dir=tmp_path / "c" / "live")["status"] == "no_actuals"


def test_explicit_mode_marker_wins():
    led = pl.DataFrame({"fc_id": ["a", "b", "c"], "mode": ["live", "replay", None]})
    live, rule = L.select_live(led, D, live_dates=set())
    assert live["fc_id"].to_list() == ["a"] and "marker" in rule
    live, _ = L.select_live(led, D, live_dates={D})          # null marker -> date rule
    assert live["fc_id"].to_list() == ["a", "c"]


def test_summary_pools_days_and_driver(tmp_path):
    out = tmp_path / "live"
    for i, d in enumerate([D, D + timedelta(days=1)]):
        sub = tmp_path / f"l{i}"
        lake = make_lake(sub, d=d, ledger_rows=[fc("R1", 2, 0, 60 + 2 * (i + 1), 70)],
                         actual_rows=[act("R1", 2, _m(60))])
        L.score_live_day(lake, d, out_dir=out)
    s = json.loads((out / "summary.json").read_text())
    assert s["days_scored"] == 2 and s["first_day"] == str(D)
    assert s["pooled"]["n"] == 2 and s["pooled"]["mae_model"] == pytest.approx(3.0)
    assert s["pooled"]["mae_cf"] == pytest.approx(10.0)
    # Driver: picks pending live ledger dates <= last_file - 2, skips already scored ones.
    lake = make_lake(tmp_path / "drv", ledger_rows=[fc("R1", 2, 0, 61, 70)], actual_rows=[act("R1", 2, _m(60))])
    dout = tmp_path / "drv_out"
    assert L.run(lake, out_dir=dout, last_file=D + timedelta(days=1), log=None)["dates"] == []
    info = L.run(lake, out_dir=dout, last_file=D + timedelta(days=2), log=None)
    assert info["results"][str(D)]["status"] == "scored"
    assert L.run(lake, out_dir=dout, last_file=D + timedelta(days=2), log=None)["dates"] == []
    assert L.run(tmp_path / "nolake", out_dir=dout, last_file=None, log=None)["dates"] == []


# ------------------------------------------------------------------------------- daily hook
def test_daily_hook_failure_is_isolated(tmp_path, monkeypatch):
    import jobs.daily as daily

    def boom(*a, **k):
        raise RuntimeError("live scoring exploded")

    monkeypatch.setattr(L, "run", boom)
    steps = {"sync": lambda c: {}, "audit": lambda c: {}, "prospective": lambda c: {"champion": "x"},
             "drift": lambda c: {"status": "OK", "reasons": []}}
    args = ["--out", str(tmp_path), "--lake", str(tmp_path / "lake"), "--live-out", str(tmp_path / "live")]
    assert daily.run(args, steps=steps) == 0
    st = json.loads((tmp_path / "last_status.json").read_text())
    assert st["drift"]["status"] == "OK" and "exploded" in st["live_score"]["error"]
    assert st["errors"] == {}
    # Even a step replacement that raises is contained.
    assert daily.run(args, steps={**steps, "live_score": boom}) == 0
    # Existing exit-code semantics unchanged.
    assert daily.run(args, steps={**steps, "drift": lambda c: {"status": "WARN", "reasons": ["w"]}}) == 1


def test_daily_hook_runs_live_scoring(tmp_path):
    import jobs.daily as daily

    lake = make_lake(tmp_path, ledger_rows=[fc("R1", 2, 0, 61, 70)], actual_rows=[act("R1", 2, _m(60))])

    class Sync:
        last_file_date = D + timedelta(days=2)
        affected_dates: list = []

        def to_dict(self):
            return {}

    def s_sync(c):
        c["sync_obj"] = Sync()
        return {}

    steps = {"sync": s_sync, "audit": lambda c: {}, "prospective": lambda c: {"champion": "x"},
             "drift": lambda c: {"status": "OK", "reasons": []}}
    live_out = tmp_path / "live"
    assert daily.run(["--out", str(tmp_path / "p"), "--lake", str(lake), "--live-out", str(live_out)],
                     steps=steps) == 0
    assert json.loads((live_out / f"{D}.json").read_text())["status"] == "scored"


# ------------------------------------------------------------------------------- scoreboard route
def _sb(path, name, tag):
    path.mkdir(parents=True, exist_ok=True)
    (path / name).write_text(json.dumps({"meta": {"tag": tag}, "tables": {"Overall (test)": {
        "columns": ["model"], "rows": [{"model": "lgbm_q"}]}}}), encoding="utf-8")


def test_scoreboard_prefers_current_then_falls_back(tmp_path):
    from fastapi.testclient import TestClient

    from tle.api.app import create_app
    from tle.serve.fake import FakeEngine

    _sb(tmp_path, "scoreboard_v2.json", "v2")
    with TestClient(create_app(FakeEngine(), reports_dir=tmp_path)) as c:
        b = c.get("/api/v1/scoreboard").json()
        assert b["meta"]["tag"] == "v2" and b["source_file"] == "scoreboard_v2.json"
        assert b["live"] is None and b["lag_stress"] == []
    _sb(tmp_path, "scoreboard_current.json", "current")
    (tmp_path / "live").mkdir()
    (tmp_path / "live" / "summary.json").write_text(json.dumps({"days_scored": 1}), encoding="utf-8")
    with TestClient(create_app(FakeEngine(), reports_dir=tmp_path)) as c:
        b = c.get("/api/v1/scoreboard").json()
        assert b["meta"]["tag"] == "current" and b["source_file"] == "scoreboard_current.json"
        assert b["live"] == {"days_scored": 1}


def test_real_scoreboard_current_shape():
    """reports/scoreboard_current.json carries every table the web view looks up."""
    from pathlib import Path

    p = Path(__file__).resolve().parents[1] / "reports" / "scoreboard_current.json"
    if not p.exists():
        pytest.skip("scoreboard_current.json not built")
    sb = json.loads(p.read_text(encoding="utf-8"))
    names = list(sb["tables"])
    for prefix in ("Overall", "By horizon (test)", "LightGBM vs carry-forward", "By evidence freshness",
                   "Window coverage by freshness"):
        assert any(n.lower().startswith(prefix.lower()) for n in names), prefix
    overall = {r["model"]: r for r in sb["tables"]["Overall (test)"]["rows"]}
    assert {"carry_forward", "lgbm_q"} <= set(overall)
    assert sb["meta"]["champion"] == json.loads(
        (p.parents[1] / "models" / "CHAMPION.json").read_text())["model_dir"].split("/")[-1]
