"""C35: budget + collector. Fakes only: no network, no real key."""
from __future__ import annotations

import json
import threading
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest

from tle.core.ids import event_id, run_id
from tle.core.timeutil import IST
from tle.ingest.base import EventBatch
from tle.lake.writer import table_dir
from tle.live.budget import DailyBudget, in_active_hours, next_board_slot, planned_day
from tle.live.collector import Collector
from tle.live.contract import SOURCE, LiveConfig, RRResponse

FAKE_KEY = "rr_test_SECRET_9f8e7d6c5b4a"


def ist(y, m, d, hh=12, mm=0, ss=0) -> datetime:
    return datetime(y, m, d, hh, mm, ss, tzinfo=IST).astimezone(UTC)


def resp(endpoint="station_live", key="BZA", status=200, at=None, quota=None, payload=None,
         error_code=None) -> RRResponse:
    return RRResponse(endpoint=endpoint, key=key, status=status,
                      payload={"success": True, "data": {"key": key}} if payload is None else payload,
                      fetched_at=at or ist(2026, 11, 28), quota=quota or {}, error_code=error_code)


class FakeClient:
    """Records calls; `status` / `raise_exc` / `quota` steer the responses."""

    def __init__(self, clock=None, status=200, quota=None, raise_exc=None):
        self.clock, self.status, self.quota, self.raise_exc = clock, status, quota or {}, raise_exc
        self.calls: list[tuple[str, str]] = []

    def _r(self, endpoint, key):
        self.calls.append((endpoint, key))
        if self.raise_exc:
            raise self.raise_exc
        at = self.clock.now() if self.clock else ist(2026, 11, 28)
        return RRResponse(endpoint=endpoint, key=key, status=self.status,
                          payload={"success": True, "data": {"key": key}}, fetched_at=at,
                          quota=dict(self.quota))

    def station_live(self, code, hours=4):
        return self._r("station_live", code)

    def train_live(self, number, start_date=None):
        return self._r("train_live", number)

    def exceptions(self):
        return self._r("exceptions", "")


class FixedClock:
    def __init__(self, t):
        self.t = t

    def now(self):
        return self.t


SD = date(2026, 11, 28)


def _obs(train: str, station: str, at: datetime) -> pl.DataFrame:
    rid = run_id(train, SD)
    return pl.DataFrame({
        "event_id": [event_id(SOURCE, rid, station, "DEP")], "source": [SOURCE], "run_id": [rid],
        "service_date": [SD], "seq": [3], "station": [station], "event": ["DEP"],
        "occurred_at": [at], "available_at": [at], "availability": ["measured"],
        "ingested_at": [at], "reported": [True], "quality": [1.0],
    })


def fake_parse_station(payload, *, fetched_at):
    b = EventBatch(SOURCE)
    station = payload["data"]["key"]
    # Each hub's train gets a one-stop schedule so tle.live.align can place the observation
    # (real boards carry none; align then borrows the train's NTES timetable from the lake).
    tn = f"127{len(station):02d}" if station != "BZA" else "12711"
    tn = {"BZA": "12711", "EE": "12712", "TEL": "12713", "OGL": "12714"}.get(station, tn)
    b.put("schedule_rev", pl.DataFrame({"run_id": [run_id(tn, SD)], "train_no": [tn],
                                        "service_date": [SD], "seq": [1], "station": [station],
                                        "source": [SOURCE]}))
    b.put("observation", _obs(tn, station, fetched_at.replace(second=0, microsecond=0)))
    return b


def fake_parse_train(payload, *, fetched_at):
    tn = payload["data"]["key"]
    b = EventBatch(SOURCE)
    if tn == "99999":            # "not running today": nothing to parse
        return b
    b.put("schedule_rev", pl.DataFrame({"run_id": [run_id(tn, SD)], "train_no": [tn],
                                        "service_date": [SD], "seq": [1], "station": ["BZA"],
                                        "source": [SOURCE]}))
    b.put("observation", _obs(tn, "BZA", fetched_at.replace(second=0, microsecond=0)))
    return b


def make(tmp_path, *, config=None, client=None, clock=None, state=True, logs=None, **kw):
    config = config or LiveConfig()
    clock = clock or FixedClock(ist(2026, 11, 28, 12, 0))
    budget = DailyBudget(config, tmp_path / "state.json" if state else None)
    client = client if client is not None else FakeClient(clock)
    col = Collector(client, budget, tmp_path / "lake", config, parse_train=fake_parse_train,
                    parse_station=fake_parse_station, clock=clock,
                    log=(logs.append if logs is not None else (lambda m: None)), **kw)
    return col, budget, client, clock


# ---- budget ---------------------------------------------------------------------------------
def test_day_rollover_at_ist_midnight(tmp_path):
    cfg = LiveConfig(daily_budget=3, detail_daily_cap=1)
    b = DailyBudget(cfg)
    late = ist(2026, 11, 28, 23, 59, 30)
    for _ in range(2):
        assert b.allow("board", late)
        b.record(resp(at=late))
    assert not b.allow("board", late)                        # board share = 3 - 1 = 2
    assert b.status(late)["used_today"] == 2
    # 18:29:59 UTC is still the 28th in IST; 18:30 UTC is IST midnight
    assert b.status(datetime(2026, 11, 28, 18, 29, 59, tzinfo=UTC))["used_today"] == 2
    midnight = datetime(2026, 11, 28, 18, 30, tzinfo=UTC)
    st = b.status(midnight)
    assert st["used_today"] == 0 and st["day_ist"] == "2026-11-29"
    assert b.allow("board", midnight)


def test_detail_cap_and_reserved_share():
    cfg = LiveConfig(daily_budget=5, detail_daily_cap=2)
    b = DailyBudget(cfg)
    t = ist(2026, 11, 28, 10)
    for _ in range(2):
        assert b.allow("detail", t)
        b.record(resp("train_live", "12711", at=t))
    assert not b.allow("detail", t)
    assert b.allow("board", t)
    for _ in range(3):
        assert b.allow("board", t)
        b.record(resp(at=t))
    assert not b.allow("board", t) and not b.allow("exceptions", t)
    st = b.status(t)
    assert st["used_today"] == 5 and st["detail_used_today"] == 2 and st["exhausted"]
    assert st["next_board_at"] is None
    # boards alone can never eat the detail share
    b2 = DailyBudget(cfg)
    for _ in range(3):
        b2.record(resp(at=t))
    assert not b2.allow("board", t) and b2.allow("detail", t)


def test_monthly_reserve_and_local_countdown():
    cfg = LiveConfig(reserve=50)
    b = DailyBudget(cfg)
    t = ist(2026, 11, 28, 10)
    b.record(resp(at=t, quota={"remaining_month": 52, "limit_month": 30000}))
    assert b.allow("board", t)
    b.record(resp(at=t))                                  # no header -> local countdown 51
    assert b.status(t)["remaining_month"] == 51 and b.allow("detail", t)
    b.record(resp(at=t))                                  # 50 == reserve -> exhausted
    st = b.status(t)
    assert st["remaining_month"] == 50 and st["exhausted"]
    assert not any(b.allow(k, t) for k in ("board", "detail", "exceptions"))
    # next IST day: exactly one probe call to notice a provider-side monthly reset
    t2 = ist(2026, 11, 29, 6)
    assert b.allow("board", t2)
    b.record(resp(at=t2, quota={"remaining_month": 49}))
    assert not b.allow("board", t2)
    t3 = ist(2026, 11, 30, 6)
    assert b.allow("board", t3)
    b.record(resp(at=t3, quota={"remaining_month": 30000}))   # month reset seen
    assert b.allow("board", t3) and not b.status(t3)["exhausted"]


def test_minute_limit_waits_for_next_minute():
    b = DailyBudget(LiveConfig())
    t = ist(2026, 11, 28, 10, 0, 20)
    b.record(resp(at=t, quota={"remaining_min": 0}))
    assert not b.allow("board", t + timedelta(seconds=30))
    assert b.status(t)["wait_until"] is not None
    assert b.allow("board", ist(2026, 11, 28, 10, 1, 0))


def test_429_backoff_and_gradual_recovery():
    cfg = LiveConfig(board_every_min=10)
    b = DailyBudget(cfg)
    t = ist(2026, 11, 28, 10)
    b.record(resp(at=t, status=429))
    assert b.board_interval_min() == 20
    assert not b.allow("board", t + timedelta(seconds=10))
    assert b.allow("board", t + timedelta(minutes=1))
    for i in range(1, 4):
        b.record(resp(at=t + timedelta(minutes=i), status=429))
    assert b.board_interval_min() == 60                   # 20 -> 40 -> 80 capped at 60
    assert b.status(t)["errors_today"] == 4               # errors count as calls too
    assert b.status(t)["used_today"] == 4
    # a clean response too soon does not recover
    b.record(resp(at=t + timedelta(minutes=10)))
    assert b.board_interval_min() == 60
    # each RECOVER_MIN of clean responses halves the interval, down to the base
    b.record(resp(at=t + timedelta(minutes=34)))
    assert b.board_interval_min() == 30
    b.record(resp(at=t + timedelta(minutes=50)))
    assert b.board_interval_min() == 30
    b.record(resp(at=t + timedelta(minutes=65)))
    assert b.board_interval_min() == 15
    b.record(resp(at=t + timedelta(minutes=96)))
    assert b.board_interval_min() == 10
    b.record(resp(at=t + timedelta(minutes=200)))
    assert b.board_interval_min() == 10


def test_backoff_slows_the_collector(tmp_path):
    clock = FixedClock(ist(2026, 11, 28, 10, 0))
    col, budget, client, _ = make(tmp_path, clock=clock)
    budget.record(resp(at=clock.t, status=429))           # interval 10 -> 20 min
    clock.t = ist(2026, 11, 28, 10, 1)
    col.tick()
    n = len([c for c in client.calls if c[0] == "station_live"])
    assert n == 4
    clock.t = ist(2026, 11, 28, 10, 12)                   # same 20-min slot -> no sweep
    col.tick()
    assert len([c for c in client.calls if c[0] == "station_live"]) == 4
    clock.t = ist(2026, 11, 28, 10, 20)
    col.tick()
    assert len([c for c in client.calls if c[0] == "station_live"]) == 8


def test_persistence_across_restart(tmp_path):
    cfg = LiveConfig(daily_budget=10, detail_daily_cap=4)
    path = tmp_path / "live" / "state.json"
    t = ist(2026, 11, 28, 9)
    b = DailyBudget(cfg, path)
    for _ in range(3):
        b.record(resp(at=t))
    b.record(resp("train_live", "12711", at=t, quota={"remaining_month": 1234}))
    b.record(resp(at=t, status=429))
    assert path.exists() and not path.with_name("state.json.tmp").exists()
    b2 = DailyBudget(cfg, path)                           # "restart"
    st = b2.status(t)
    assert st["used_today"] == 5 and st["detail_used_today"] == 1
    assert st["remaining_month"] == 1233
    assert b2.board_interval_min() == 20
    # 4 of 6 non-detail calls used, but the 429 wait-until-next-minute survives the restart too
    assert not b2.allow("board", t)
    assert b2.allow("board", t + timedelta(minutes=1))
    path.write_text("{not json", encoding="utf-8")        # corrupt state never crashes
    assert DailyBudget(cfg, path).status(t)["used_today"] == 0


def test_active_hours_window(tmp_path):
    cfg = LiveConfig()
    assert not in_active_hours(ist(2026, 11, 28, 4, 59), cfg)
    assert in_active_hours(ist(2026, 11, 28, 5, 0), cfg)
    assert in_active_hours(ist(2026, 11, 28, 23, 59, 59), cfg)
    assert not in_active_hours(ist(2026, 11, 29, 0, 0), cfg)
    assert next_board_slot(ist(2026, 11, 28, 23, 55), 10, cfg) == ist(2026, 11, 29, 5, 0)
    clock = FixedClock(ist(2026, 11, 28, 3, 0))
    col, budget, client, _ = make(tmp_path, clock=clock)
    out = col.tick()
    assert client.calls == [] and out["boards"] is None
    assert col.sweep_boards()["skipped"] == "inactive"
    assert budget.status(clock.t)["next_board_at"] == ist(2026, 11, 28, 5, 0).isoformat()
    clock.t = ist(2026, 11, 28, 5, 0)
    col.tick()
    assert sorted(k for e, k in client.calls if e == "station_live") == sorted(LiveConfig().hubs)
    assert ("exceptions", "") in client.calls


def test_planned_day_fits_developer_plan():
    p = planned_day(LiveConfig())
    assert p["board_slots"] == 114 and p["board_calls"] == 456 and p["exceptions_calls"] == 19
    assert p["max_calls_day"] <= 900
    assert p["max_calls_31d"] <= 30000 - LiveConfig().reserve


def test_small_sandbox_can_reserve_two_searches(tmp_path, monkeypatch):
    monkeypatch.setenv("TLE_LIVE_HUBS", "BZA")
    monkeypatch.setenv("TLE_LIVE_DAILY_BUDGET", "3")
    monkeypatch.setenv("TLE_LIVE_DETAIL_CAP", "2")
    monkeypatch.setenv("TLE_LIVE_EXCEPTIONS_MIN", "0")
    monkeypatch.setenv("TLE_LIVE_MONTHLY_RESERVE", "5")
    config = LiveConfig.from_env()
    col, budget, client, clock = make(tmp_path, config=config)
    col.tick()
    assert client.calls == [("station_live", "BZA")]
    assert col.sweep_exceptions()["skipped"] == "disabled"
    assert col.fetch_train("12711")["reason"] == "ok"
    assert col.fetch_train("12712")["reason"] == "ok"
    assert col.fetch_train("12713")["reason"] == "budget"
    assert config.reserve == 5 and planned_day(config)["exceptions_calls"] == 0
    assert budget.status(clock.t)["used_today"] == 3


# ---- collector ------------------------------------------------------------------------------
def test_fetch_train_reasons(tmp_path):
    clock = FixedClock(ist(2026, 11, 28, 12))
    cfg = LiveConfig(daily_budget=10, detail_daily_cap=2, detail_ttl_s=180)
    col, budget, client, _ = make(tmp_path, config=cfg, clock=clock)
    r = col.fetch_train("12711")
    assert r == {"run_id": "12711:2026-11-28", "fetched": True, "reason": "ok"}
    r = col.fetch_train("12711")
    assert r["reason"] == "cached" and not r["fetched"] and r["run_id"] == "12711:2026-11-28"
    assert col.fetch_train("12711", SD)["reason"] == "cached"   # same run, explicit date
    assert len(client.calls) == 1
    clock.t += timedelta(seconds=181)                      # TTL expired -> fetch again
    assert col.fetch_train("12711")["reason"] == "ok"
    assert len(client.calls) == 2
    assert col.fetch_train("12712")["reason"] == "budget"  # detail cap 2 reached
    assert len(client.calls) == 2
    # not running: parser yields nothing
    col2, *_ = make(tmp_path / "b", clock=clock)
    assert col2.fetch_train("99999") == {"run_id": None, "fetched": True, "reason": "not_running"}
    # no key -> client None
    col3, _, _, _ = make(tmp_path / "c", clock=clock, client=None)
    col3.client = None
    assert col3.fetch_train("12711") == {"run_id": None, "fetched": False, "reason": "no_key"}
    assert col3.tick()["boards"]["skipped"] == "no_key"
    assert col3.health()["key_configured"] is False


def test_fetch_train_not_found_and_error(tmp_path):
    clock = FixedClock(ist(2026, 11, 28, 12))
    col, budget, client, _ = make(tmp_path, clock=clock, client=FakeClient(clock, status=404))
    assert col.fetch_train("00001")["reason"] == "not_found"
    assert col.fetch_train("00001")["reason"] == "cached"
    client.status = 500
    assert col.fetch_train("00002")["reason"] == "error"
    assert budget.status(clock.t)["used_today"] == 2 and budget.status(clock.t)["errors_today"] == 2


def test_failing_client_does_not_stop_tick(tmp_path):
    clock = FixedClock(ist(2026, 11, 28, 12))
    logs: list[str] = []
    boom = ConnectionError(f"proxy said: bad header X-Api-Key={FAKE_KEY}")
    client = FakeClient(clock, raise_exc=boom)
    col, budget, _, _ = make(tmp_path, clock=clock, client=client, logs=logs, secrets=(FAKE_KEY,))
    out = col.tick()                                      # must not raise
    assert out["boards"]["calls"] == 4
    assert col.errors == 5                                # 4 boards + exceptions
    assert budget.status(clock.t)["used_today"] == 5      # failed calls still count
    assert budget.status(clock.t)["errors_today"] == 5
    assert col.fetch_train("12711")["reason"] == "error"
    # a parser that blows up is also contained
    client.raise_exc = None
    col._parse_station = lambda p, fetched_at: (_ for _ in ()).throw(ValueError("bad json"))
    clock.t += timedelta(minutes=10)
    col.tick()
    h = col.health()
    assert all(v is None for v in h["hubs"].values()) and h["errors"] >= 10
    # the API key never shows up in logs, health or the state file
    blob = "\n".join(logs) + json.dumps(h) + (tmp_path / "state.json").read_text(encoding="utf-8")
    assert FAKE_KEY not in blob and "***" in "\n".join(logs)


def test_env_key_scrubbed_without_explicit_secret(tmp_path, monkeypatch):
    monkeypatch.setenv("RAILRADAR_API_KEY", FAKE_KEY)
    clock = FixedClock(ist(2026, 11, 28, 12))
    logs: list[str] = []
    col, *_ = make(tmp_path, clock=clock, logs=logs,
                   client=FakeClient(clock, raise_exc=RuntimeError(f"key={FAKE_KEY}")))
    col.tick()
    assert logs and FAKE_KEY not in "\n".join(logs) and FAKE_KEY not in json.dumps(col.health())


def test_board_sweep_writes_idempotently(tmp_path):
    clock = FixedClock(ist(2026, 11, 28, 12, 0, 5))
    col, budget, client, _ = make(tmp_path, clock=clock)
    out = col.sweep_boards()
    assert out["calls"] == 4 and out["rows"] == 8 and out["skipped"] is None   # 4 schedule + 4 obs
    files = list(table_dir(tmp_path / "lake", "observation").rglob("*.parquet"))
    assert len(files) == 1 and f"source={SOURCE}" in str(files[0])
    first = pl.read_parquet(files[0])
    assert first.height == 4
    clock.t = ist(2026, 11, 28, 12, 0, 40)                # same minute -> same events again
    col.sweep_boards()
    again = pl.read_parquet(files[0])
    assert again.height == 4 and again.sort("event_id").equals(first.sort("event_id"))
    h = col.health()
    assert all(h["hubs"][hub] for hub in LiveConfig().hubs)
    assert set(h["budget"]) >= {"used_today", "daily_budget", "detail_used_today",
                                "remaining_month", "exhausted", "next_board_at"}
    assert h["budget"]["used_today"] == 8


def test_tick_schedule_and_exceptions_hourly(tmp_path):
    clock = FixedClock(ist(2026, 11, 28, 12, 0))
    col, budget, client, _ = make(tmp_path, clock=clock)
    for minute in range(0, 61, 1):                        # one tick per minute for an hour
        clock.t = ist(2026, 11, 28, 12, 0) + timedelta(minutes=minute)
        col.tick()
    boards = [c for c in client.calls if c[0] == "station_live"]
    excs = [c for c in client.calls if c[0] == "exceptions"]
    assert len(boards) == 7 * 4                           # slots 12:00 .. 13:00
    assert len(excs) == 2                                 # 12:00 and 13:00
    assert col.sweep_exceptions()["skipped"] == "not_due"


def test_budget_exhaustion_stops_calls(tmp_path):
    clock = FixedClock(ist(2026, 11, 28, 12, 0))
    cfg = LiveConfig(daily_budget=6, detail_daily_cap=1)
    col, budget, client, _ = make(tmp_path, config=cfg, clock=clock)
    for minute in range(0, 120, 10):
        clock.t = ist(2026, 11, 28, 12, 0) + timedelta(minutes=minute)
        col.tick()
    assert len(client.calls) == 5                         # 6 - 1 detail share
    assert col.fetch_train("12711")["reason"] == "ok"
    assert col.fetch_train("12712")["reason"] == "budget"
    assert len(client.calls) == 6 and budget.status(clock.t)["exhausted"]


def test_run_forever_stops(tmp_path):
    col, _, client, _ = make(tmp_path)
    stop = threading.Event()
    th = threading.Thread(target=col.run_forever, args=(stop,), kwargs={"poll_s": 0.01})
    th.start()
    stop.set()
    th.join(timeout=5)
    assert not th.is_alive()


# ---- CLI ------------------------------------------------------------------------------------
def _job():
    import importlib.util
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("jobs_collector", root / "jobs" / "collector.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_cli_no_key_exits_2_and_dry_run(tmp_path, monkeypatch, capsys):
    job = _job()
    monkeypatch.delenv("RAILRADAR_API_KEY", raising=False)
    monkeypatch.setattr(job, "ROOT", tmp_path)            # no .env there
    state = str(tmp_path / "state.json")
    assert job.main(["--state", state, "--once"]) == 2
    assert "RAILRADAR_API_KEY" in capsys.readouterr().err
    assert job.main(["--state", state, "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "BZA" in out and "456" in out and "NO" in out


def test_cli_dotenv(tmp_path, monkeypatch):
    job = _job()
    for name in ("RAILRADAR_API_KEY", "TLE_X_DEMO"):          # set+del so teardown restores
        monkeypatch.setenv(name, "x")
        monkeypatch.delenv(name)
    env = tmp_path / ".env"
    env.write_text(f"# comment\nexport RAILRADAR_API_KEY=\"{FAKE_KEY}\"\nTLE_X_DEMO=a b # note\n",
                   encoding="utf-8")
    names = job.load_dotenv(env)
    import os
    assert names == ["RAILRADAR_API_KEY", "TLE_X_DEMO"]
    assert os.environ["RAILRADAR_API_KEY"] == FAKE_KEY and os.environ["TLE_X_DEMO"] == "a b"
    monkeypatch.setenv("TLE_X_DEMO", "kept")
    assert job.load_dotenv(env) == [] and os.environ["TLE_X_DEMO"] == "kept"


@pytest.mark.parametrize("hh,ok", [(4, False), (5, True), (23, True)])
def test_board_due_respects_hours(tmp_path, hh, ok):
    col, *_ = make(tmp_path)
    assert col.board_due(ist(2026, 11, 28, hh, 30)) is ok
