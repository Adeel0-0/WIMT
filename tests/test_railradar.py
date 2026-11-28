"""C34: RailRadar HTTP client + pure adapter. No network: httpx.MockTransport only."""
from __future__ import annotations

import copy
import json
import logging
from datetime import date, datetime, timezone
from pathlib import Path

import httpx
import polars as pl
import pytest

from tle.core.ids import event_id
from tle.core.schema import TABLES, conform
from tle.ingest.railradar import boards_seen, parse_station_live, parse_train_live
from tle.live.client import MAX_ATTEMPTS, HttpRailRadarClient, parse_quota
from tle.live.contract import ENV_KEY, SOURCE, RailRadarClient

FIX = Path(__file__).parent / "fixtures" / "railradar"
FETCHED = datetime(2026, 11, 25, 0, 0, 0, tzinfo=timezone.utc)
KEY = "rr_live_SECRET_abc123XYZ"


def load(name: str) -> dict:
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def utc(*a) -> datetime:
    return datetime(*a, tzinfo=timezone.utc)


def rows(df: pl.DataFrame) -> list[dict]:
    return df.to_dicts()


def obs_by(batch, seq: int, event: str) -> dict:
    hits = [r for r in rows(batch.get("observation")) if r["seq"] == seq and r["event"] == event]
    assert len(hits) == 1, (seq, event, hits)
    return hits[0]


# ================================================================== adapter: train live
def test_docs_train_sample_maps_to_canonical():
    b = parse_train_live(load("train_live_docs.json"), fetched_at=FETCHED)
    sched = b.get("schedule_rev")
    assert sched.height == 3
    assert set(sched["run_id"]) == {"12919:2026-11-02"}
    assert sched["stop_kind"].to_list() == ["origin", "passenger", "terminus"]
    assert sched["train_name"][0] == "Malwa SF Express" and sched["category"][0] == "Express"
    first = sched.row(0, named=True)
    assert first["sched_dep"] == utc(2026, 11, 2, 6, 20) and first["sched_arr"] is None
    assert sched.row(1, named=True)["sched_arr"] == utc(2026, 11, 2, 6, 22)

    dep = obs_by(b, 1, "DEP")
    assert dep["occurred_at"] == utc(2026, 11, 2, 6, 27, 54)          # 11:57:54 IST
    assert dep["reported"] is True and dep["delay_min"] == 8 and dep["platform"] == "1"
    assert dep["available_at"] == utc(2026, 11, 2, 8, 31, 51)          # lastUpdatedAt 14:01:51 IST
    assert dep["ingested_at"] == FETCHED
    assert dep["availability"] == "measured" and dep["source"] == SOURCE
    assert dep["station"] == "DADN" and dep["service_date"] == date(2026, 11, 2)
    # non-halting stops without actual times -> no observations
    obs = b.get("observation")
    assert set(obs.filter(pl.col("event") != "POS")["seq"]) == {1}


def test_current_location_is_unreported_pos():
    b = parse_train_live(load("train_live_docs.json"), fetched_at=FETCHED)
    pos = obs_by(b, 19, "POS")
    assert pos["reported"] is False
    assert pos["station"] == "UJN" and pos["delay_min"] == 4
    assert pos["occurred_at"] == utc(2026, 11, 2, 8, 31, 51)


def test_overnight_run_ist_to_utc_and_day_offsets():
    b = parse_train_live(load("train_live_overnight.json"), fetched_at=FETCHED)
    s = {r["seq"]: r for r in rows(b.get("schedule_rev"))}
    assert s[1]["sched_dep"] == utc(2026, 11, 24, 17, 0)               # 22:30 IST day 1
    assert s[2]["sched_arr"] == utc(2026, 11, 24, 18, 10)              # 23:40 IST day 1
    assert s[3]["sched_arr"] == utc(2026, 11, 24, 18, 50)              # 00:20 IST day 2
    assert s[3]["sched_dep"] == utc(2026, 11, 24, 18, 52)
    assert s[4]["sched_arr"] == utc(2026, 11, 24, 21, 10)              # 02:40, no day -> inferred day 2
    assert s[4]["sched_dep"] == utc(2026, 11, 24, 21, 25)
    assert s[5]["sched_arr"] == utc(2026, 11, 24, 23, 40)              # 05:10 IST day 2
    assert s[5]["stop_kind"] == "terminus" and s[1]["stop_kind"] == "origin"
    assert all(s[k]["service_date"] == date(2026, 11, 24) for k in s)
    assert s[1]["run_id"] == "12728:2026-11-24" and s[1]["train_no"] == "12728"
    # monotone schedule
    times = [t for k in sorted(s) for t in (s[k]["sched_arr"], s[k]["sched_dep"]) if t is not None]
    assert times == sorted(times)

    dep = obs_by(b, 1, "DEP")
    assert dep["occurred_at"] == utc(2026, 11, 24, 17, 4) and dep["reported"] is True
    pas = obs_by(b, 2, "PASS")                                         # non-halt -> PASS, HH:MM actual
    assert pas["occurred_at"] == utc(2026, 11, 24, 18, 17) and pas["reported"] is True
    assert pas["delay_min"] == 7
    arr = obs_by(b, 3, "ARR")
    assert arr["occurred_at"] == utc(2026, 11, 24, 18, 59) and arr["reported"] is True
    assert arr["delay_min"] == 9
    pos = obs_by(b, 3, "POS")
    assert pos["lat"] == pytest.approx(17.2711) and pos["lon"] == pytest.approx(80.1601)


def test_evidence_rule_only_observed_is_reported():
    b = parse_train_live(load("train_live_overnight.json"), fetched_at=FETCHED)
    inferred = obs_by(b, 3, "DEP")                                     # departureProvenance=inferred
    assert inferred["reported"] is False and inferred["quality"] == pytest.approx(0.5)
    obs = b.get("observation")
    # BZA (seq 4) only has expected times + provenance "predicted": never an observation
    assert obs.filter(pl.col("seq") == 4).height == 0
    # every reported row is an observed actual; expected time 02:52 IST never appears
    assert utc(2026, 11, 24, 21, 22) not in obs["occurred_at"].to_list()
    reported = obs.filter(pl.col("reported"))
    assert set(zip(reported["seq"], reported["event"])) == {(1, "DEP"), (2, "PASS"), (3, "ARR")}
    assert obs.filter(pl.col("event") == "POS")["reported"].to_list() == [False]


def test_observed_provenance_required_even_with_actual_time():
    p = load("train_live_docs.json")
    p["data"]["route"][0]["provenance"] = "estimated"
    dep = obs_by(parse_train_live(p, fetched_at=FETCHED), 1, "DEP")
    assert dep["reported"] is False


def test_event_ids_are_stable_and_idempotent():
    p = load("train_live_overnight.json")
    a = parse_train_live(p, fetched_at=FETCHED).get("observation")
    b = parse_train_live(copy.deepcopy(p), fetched_at=utc(2026, 11, 26)).get("observation")
    assert a["event_id"].to_list() == b["event_id"].to_list()
    assert a["event_id"].n_unique() == a.height
    dep = obs_by(parse_train_live(p, fetched_at=FETCHED), 1, "DEP")
    ms = int(utc(2026, 11, 24, 17, 4).timestamp() * 1000)
    assert dep["event_id"] == event_id(SOURCE, "12728:2026-11-24", 1, "DEP", ms)
    # a later poll with a new lastUpdatedAt keeps the same id for the same departure
    p2 = copy.deepcopy(p)
    p2["data"]["lastUpdatedAt"] = "2026-11-25T02:00:00+05:30"
    dep2 = obs_by(parse_train_live(p2, fetched_at=FETCHED), 1, "DEP")
    assert dep2["event_id"] == dep["event_id"]


def test_available_at_clamped_to_occurred_at():
    p = load("train_live_overnight.json")
    p["data"]["lastUpdatedAt"] = "2026-11-24T22:00:00+05:30"           # before the 22:34 departure
    b = parse_train_live(p, fetched_at=FETCHED)
    obs = b.get("observation")
    assert (obs["available_at"] >= obs["occurred_at"]).all()
    dep = obs_by(b, 1, "DEP")
    assert dep["available_at"] == dep["occurred_at"] == utc(2026, 11, 24, 17, 4)


def test_exceptions_cancelled_and_diverted_only():
    b = parse_train_live(load("train_live_overnight.json"), fetched_at=FETCHED)
    exc = rows(b.get("exception"))
    assert len(exc) == 1                                                 # "rescheduled" dropped
    e = exc[0]
    assert e["kind"] == "diverted" and e["from_seq"] == 3 and e["to_seq"] == 5
    assert e["available_at"] == utc(2026, 11, 24, 19, 40) and e["source"] == SOURCE

    c = parse_train_live(load("train_live_cancelled.json"), fetched_at=FETCHED)
    exc = rows(c.get("exception"))
    assert [r["kind"] for r in exc] == ["cancelled"]
    assert exc[0]["run_id"] == "12805:2026-11-25" and exc[0]["from_seq"] is None
    assert c.get("observation").height == 0
    assert c.get("schedule_rev").height == 2


def test_status_cancelled_without_exception_item_still_emits_one():
    p = load("train_live_cancelled.json")
    p["data"]["exceptions"] = []
    exc = parse_train_live(p, fetched_at=FETCHED).get("exception")
    assert exc["kind"].to_list() == ["cancelled"]


def test_empty_route_error_body_and_junk_do_not_crash():
    e = parse_train_live(load("train_live_empty_route.json"), fetched_at=FETCHED)
    assert e.counts() == {"schedule_rev": 0, "observation": 0, "exception": 0}
    for junk in (load("error_train_not_running.json"), {}, {"success": True, "data": None},
                 {"data": {"trainNumber": "1"}}, {"data": {"startDate": "bad", "trainNumber": "1"}},
                 {"data": {"trainNumber": "12919", "startDate": "2026-11-02",
                           "route": [None, {"sequence": "x"}, {"sequence": 1, "scheduledDeparture": "25:99"}],
                           "currentLocation": "nope", "exceptions": "nope"}}):
        b = parse_train_live(junk, fetched_at=FETCHED)
        assert b.get("observation").height == 0
    # unknown time values -> nulls, stop still in schedule
    b = parse_train_live({"data": {"trainNumber": "12919", "startDate": "2026-11-02",
                                   "route": [{"sequence": 1, "scheduledDeparture": "25:99"}]}},
                         fetched_at=FETCHED)
    assert b.get("schedule_rev")["sched_dep"].to_list() == [None]


def test_train_no_normalised_in_run_id():
    b = parse_train_live(load("train_live_empty_route.json") | {
        "data": {"trainNumber": "7001", "startDate": "2026-11-24",
                 "route": [{"sequence": 1, "stationCode": "abc", "scheduledDeparture": "10:00"}]}},
        fetched_at=FETCHED)
    r = b.get("schedule_rev").row(0, named=True)
    assert r["run_id"] == "07001:2026-11-24" and r["station"] == "ABC"
    assert r["sched_dep"] == utc(2026, 11, 24, 4, 30)


def test_fetched_at_must_be_aware():
    with pytest.raises(ValueError):
        parse_train_live(load("train_live_docs.json"), fetched_at=datetime(2026, 11, 25))


# ================================================================== adapter: station board
def test_docs_station_board():
    p = load("station_live_docs.json")
    b = parse_station_live(p, fetched_at=FETCHED)
    obs = rows(b.get("observation"))
    assert len(obs) == 1                                                # only the at-station row
    o = obs[0]
    assert o["run_id"] == "12920:2026-11-01" and o["event"] == "ARR" and o["seq"] == 234
    assert o["station"] == "INDB" and o["service_date"] == date(2026, 11, 1)
    assert o["occurred_at"] == utc(2026, 11, 2, 8, 5)                   # 13:35 IST on day 2
    assert o["reported"] is True and o["quality"] == pytest.approx(0.5) and o["platform"] == "4"
    # meta.timestamp 13:34:39 IST is before 13:35 -> clamp
    assert o["available_at"] == o["occurred_at"]
    assert o["ingested_at"] == FETCHED and o["availability"] == "measured"
    assert boards_seen(p) == [("12920", date(2026, 11, 1)), ("19313", date(2026, 11, 2)),
                              ("11703", date(2026, 11, 1))]


def test_station_board_variants():
    p = load("station_live_variants.json")
    b = parse_station_live(p, fetched_at=FETCHED)
    obs = {r["run_id"]: r for r in rows(b.get("observation"))}
    assert set(obs) == {"12728:2026-11-24", "12727:2026-11-24", "17230:2026-11-24",
                        "12604:2026-11-24", "12861:2026-11-25"}
    assert all(r["reported"] for r in obs.values())
    a = obs["12728:2026-11-24"]                                          # departedAt given
    assert a["event"] == "DEP" and a["occurred_at"] == utc(2026, 11, 24, 21, 28)
    assert a["quality"] == pytest.approx(0.8) and a["delay_min"] == 3   # board time: may be sched+delay
    assert a["available_at"] == utc(2026, 11, 24, 21, 30)               # meta.timestamp 03:00 IST
    b2 = obs["12727:2026-11-24"]                                         # scheduled + delay
    assert b2["occurred_at"] == utc(2026, 11, 24, 20, 45) and b2["quality"] == pytest.approx(0.5)
    c = obs["17230:2026-11-24"]
    assert c["event"] == "ARR" and c["occurred_at"] == utc(2026, 11, 24, 21, 25)
    d = obs["12604:2026-11-24"]                                          # 23:58 -> 00:08 overnight dep
    assert d["event"] == "DEP" and d["occurred_at"] == utc(2026, 11, 24, 21, 28)
    e = obs["12861:2026-11-25"]
    assert e["occurred_at"] == utc(2026, 11, 24, 21, 22) and e["quality"] == pytest.approx(0.8)
    # expected times of upcoming/scheduled rows never become observations
    assert "12740:2026-11-24" not in obs and "22204:2026-11-25" not in obs
    exc = rows(b.get("exception"))
    assert [(r["run_id"], r["kind"]) for r in exc] == [("12805:2026-11-25", "cancelled")]
    assert len(boards_seen(p)) == 8                                     # junk rows skipped


def test_station_board_idempotent_and_error_body():
    p = load("station_live_variants.json")
    a = parse_station_live(p, fetched_at=FETCHED).get("observation")["event_id"].to_list()
    b = parse_station_live(p, fetched_at=utc(2026, 12, 1)).get("observation")["event_id"].to_list()
    assert a == b
    err = load("error_too_many_requests.json")
    assert parse_station_live(err, fetched_at=FETCHED).counts() == {
        "schedule_rev": 0, "observation": 0, "exception": 0}
    assert boards_seen(err) == [] and boards_seen({"data": {"trains": None}}) == []


def test_station_board_and_train_detail_share_event_id():
    """Same departure seen on a board (departedAt) and in train detail dedupes in the lake."""
    board = {"data": {"station": {"code": "DADN"}, "trains": [{
        "train": {"number": "12919"},
        "stop": {"sequence": 1, "departure": "11:50", "day": 1, "isHalt": True},
        "live": {"type": "departed", "startDate": "2026-11-02",
                 "departedAt": "2026-11-02T11:57:54+05:30", "delayMinutes": 8}}]}}
    bo = obs_by(parse_station_live(board, fetched_at=FETCHED), 1, "DEP")
    tr = obs_by(parse_train_live(load("train_live_docs.json"), fetched_at=FETCHED), 1, "DEP")
    assert bo["event_id"] == tr["event_id"]


@pytest.mark.parametrize("name,fn", [
    ("train_live_docs.json", parse_train_live), ("train_live_overnight.json", parse_train_live),
    ("train_live_cancelled.json", parse_train_live), ("train_live_empty_route.json", parse_train_live),
    ("station_live_docs.json", parse_station_live), ("station_live_variants.json", parse_station_live),
])
def test_batches_conform_to_canonical_schemas(name, fn):
    b = fn(load(name), fetched_at=FETCHED)
    assert b.source == SOURCE
    for table in ("schedule_rev", "observation", "exception"):
        df = b.get(table)
        assert df.schema == pl.Schema(TABLES[table])
        assert conform(df, table).equals(df)
    obs = b.get("observation")
    if obs.height:
        assert obs["source"].to_list() == [SOURCE] * obs.height
        assert set(obs["availability"]) == {"measured"}
        assert obs["event"].is_in(["ARR", "DEP", "PASS", "POS"]).all()
        assert (obs["available_at"] >= obs["occurred_at"]).all()
        assert obs["event_id"].n_unique() == obs.height


# ================================================================== client
class Recorder:
    """MockTransport handler that replays a scripted list of responses / exceptions."""

    def __init__(self, script):
        self.script = list(script)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        item = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(item, Exception):
            raise item
        return item


QUOTA = {"X-RateLimit-Limit-Month": "30000", "X-RateLimit-Remaining-Month": "29876",
         "X-RateLimit-Limit-Min": "30", "X-RateLimit-Remaining-Min": "29"}


def make(script, tmp_path, **kw):
    rec = Recorder(script)
    sleeps: list[float] = []
    client = HttpRailRadarClient(
        kw.pop("api_key", KEY), session=httpx.Client(transport=httpx.MockTransport(rec)),
        raw_dir=kw.pop("raw_dir", tmp_path / "raw"), clock=lambda: utc(2026, 11, 24, 20, 0), sleep=sleeps.append, **kw)
    return client, rec, sleeps


def ok(name: str, headers=QUOTA, status=200) -> httpx.Response:
    return httpx.Response(status, json=load(name), headers=headers)


def test_client_implements_protocol_and_hides_key(tmp_path):
    c, _, _ = make([ok("train_live_docs.json")], tmp_path)
    proto: RailRadarClient = c                                          # static conformance
    for name in ("train_live", "station_live", "exceptions"):
        assert callable(getattr(proto, name))
    assert KEY not in repr(c) and KEY not in str(c)


def test_train_live_request_header_and_quota(tmp_path):
    c, rec, _ = make([ok("train_live_docs.json")], tmp_path)
    r = c.train_live("12919", date(2026, 11, 2))
    req = rec.requests[0]
    assert req.method == "GET" and req.url.path == "/v1/trains/12919/live"
    assert req.url.host == "api.railradar.in"
    assert dict(req.url.params) == {"date": "2026-11-02"}
    assert req.headers["X-Api-Key"] == KEY
    assert KEY not in str(req.url)
    assert r.status == 200 and r.endpoint == "train_live" and r.key == "12919"
    assert r.error_code is None and r.payload["data"]["trainNumber"] == "12919"
    assert r.quota == {"limit_month": 30000, "remaining_month": 29876, "limit_min": 30, "remaining_min": 29}
    assert r.fetched_at == utc(2026, 11, 24, 20, 0)


def test_train_live_omits_date_and_station_and_exceptions_paths(tmp_path):
    c, rec, _ = make([ok("train_live_docs.json", headers={})], tmp_path)
    r = c.train_live("12919")
    assert "date" not in rec.requests[0].url.params and r.quota == {}
    c, rec, _ = make([ok("station_live_docs.json")], tmp_path)
    r = c.station_live("indb", hours=6)
    assert rec.requests[0].url.path == "/v1/stations/INDB/live"
    assert dict(rec.requests[0].url.params) == {"hours": "6"} and r.key == "INDB"
    with pytest.raises(ValueError):
        c.station_live("INDB", hours=5)
    c, rec, _ = make([ok("exceptions_list.json")], tmp_path)
    r = c.exceptions()
    assert rec.requests[0].url.path == "/v1/trains/exceptions" and r.key == "" and r.status == 200


def test_parse_quota_partial_and_garbage():
    assert parse_quota({"x-ratelimit-remaining-min": "0", "X-RateLimit-Limit-Month": "n/a"}) == {
        "remaining_min": 0}
    assert parse_quota({}) == {}


def test_5xx_retried_then_success(tmp_path):
    c, rec, sleeps = make([httpx.Response(503, json={"success": False, "error": {"code": "SERVICE_UNAVAILABLE"}}),
                           httpx.Response(500, json={"success": False, "error": {"code": "INTERNAL_ERROR"}}),
                           ok("train_live_docs.json")], tmp_path)
    r = c.train_live("12919")
    assert len(rec.requests) == 3 and r.status == 200 and r.error_code is None
    assert len(sleeps) == 2 and sleeps[1] > sleeps[0] > 0               # exponential backoff
    assert sleeps[0] <= 0.5 * 1.5 and sleeps[1] <= 1.0 * 1.5            # bounded jitter


def test_5xx_gives_up_after_max_attempts(tmp_path):
    c, rec, sleeps = make([httpx.Response(503, json={"success": False, "error": {"code": "SERVICE_UNAVAILABLE"}})],
                          tmp_path)
    r = c.station_live("BZA")
    assert len(rec.requests) == MAX_ATTEMPTS == 3 and len(sleeps) == 2
    assert r.status == 503 and r.error_code == "SERVICE_UNAVAILABLE"


def test_db_schema_error_not_retried(tmp_path):
    c, rec, _ = make([httpx.Response(500, json={"success": False, "error": {"code": "DB_SCHEMA_ERROR"}})], tmp_path)
    r = c.train_live("12919")
    assert len(rec.requests) == 1 and r.error_code == "DB_SCHEMA_ERROR"


@pytest.mark.parametrize("status,fixture,code", [
    (429, "error_too_many_requests.json", "TOO_MANY_REQUESTS"),
    (422, "error_train_not_running.json", "TRAIN_NOT_RUNNING"),
])
def test_4xx_and_429_never_retried(tmp_path, status, fixture, code):
    hdr = {"X-RateLimit-Remaining-Min": "0", "X-RateLimit-Remaining-Month": "120"}
    c, rec, sleeps = make([httpx.Response(status, json=load(fixture), headers=hdr)], tmp_path)
    r = c.train_live("12919", date(2026, 11, 26))
    assert len(rec.requests) == 1 and sleeps == []
    assert r.status == status and r.error_code == code
    assert r.quota == {"remaining_min": 0, "remaining_month": 120}
    assert r.payload["success"] is False


def test_4xx_without_json_body(tmp_path):
    c, rec, _ = make([httpx.Response(401, text="nope")], tmp_path)
    r = c.train_live("12919")
    assert len(rec.requests) == 1 and r.status == 401 and r.payload is None and r.error_code == "HTTP_401"


def test_network_error_retried_and_reported(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    err = httpx.ConnectError(f"boom while sending X-Api-Key={KEY}")
    c, rec, sleeps = make([err], tmp_path)
    r = c.train_live("12919")
    assert len(rec.requests) == 3 and len(sleeps) == 2
    assert r.status == 0 and r.payload is None and r.error_code == "NETWORK_ERROR"
    assert KEY not in caplog.text and "***" in caplog.text


def test_network_error_then_success(tmp_path):
    c, rec, _ = make([httpx.ReadTimeout("slow"), ok("train_live_docs.json")], tmp_path)
    r = c.train_live("12919")
    assert len(rec.requests) == 2 and r.status == 200


def test_raw_body_saved_privately_without_key(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    body = load("train_live_docs.json")
    body["meta"]["echo"] = f"key={KEY}"                                  # hostile echo of the key
    c, _, _ = make([httpx.Response(200, json=body, headers=QUOTA)], tmp_path)
    r = c.train_live("12919")
    files = list((tmp_path / "raw").rglob("*.json"))
    assert len(files) == 1
    f = files[0]
    ms = int(utc(2026, 11, 24, 20, 0).timestamp() * 1000)
    assert f.parent.name == "2026-11-25"                                 # IST date of fetch (01:30 IST)
    assert f.name == f"train_live_12919_{ms}.json"
    text = f.read_text(encoding="utf-8")
    assert KEY not in text and json.loads(text)["data"]["trainNumber"] == "12919"
    assert KEY not in caplog.text
    assert r.status == 200


def test_every_call_saves_one_file_and_errors_too(tmp_path):
    c, _, _ = make([httpx.Response(503, json={"success": False, "error": {"code": "SERVICE_UNAVAILABLE"}}),
                    ok("station_live_docs.json")], tmp_path)
    c.station_live("INDB")
    files = sorted(p.name for p in (tmp_path / "raw").rglob("*.json"))
    assert len(files) == 2 and all(n.startswith("station_live_INDB_") for n in files)


def test_raw_dir_none_disables_saving(tmp_path):
    c, _, _ = make([ok("train_live_docs.json")], tmp_path, raw_dir=None)
    c.train_live("12919")
    assert not (tmp_path / "raw").exists()


def test_key_from_env_and_missing_key(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv(ENV_KEY, KEY)
    c, rec, _ = make([ok("train_live_docs.json")], tmp_path, api_key=None)
    c.train_live("12919")
    assert rec.requests[0].headers["X-Api-Key"] == KEY and c.key_configured
    monkeypatch.delenv(ENV_KEY)
    c, rec, _ = make([ok("train_live_docs.json")], tmp_path, api_key=None)
    r = c.train_live("12919")
    assert rec.requests == [] and r.status == 0 and r.error_code == "NO_KEY"
    assert not c.key_configured
    assert KEY not in caplog.text


def test_unexpected_exception_text_redacted(tmp_path):
    """Errors raised by the transport never carry the key out of the client."""
    c, _, _ = make([httpx.RemoteProtocolError(f"bad frame {KEY}")], tmp_path)
    r = c.exceptions()
    assert r.error_code == "NETWORK_ERROR"
    assert KEY not in repr(r)
