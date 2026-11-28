"""Adapter for the RailRadar live API (https://api.railradar.in). Contract: tle/live/contract.py.

Pure functions: JSON payload (the full ``{"success", "data", "meta"}`` envelope, or just
``data``) -> canonical ``EventBatch``. No I/O, no clock, no secrets.

Time handling
    RailRadar sends IST. Times are either ISO 8601 strings with ``+05:30`` (naive ISO is read
    as IST) or ``HH:MM`` with a 1-based day number relative to the run's ``startDate``
    (``arrivalDay``/``departureDay`` on the train route, ``stop.day`` on station boards;
    day 1 = startDate, as in the docs samples). Everything is converted to UTC.
    When an ``HH:MM`` route time has no day number, the day is inferred so the schedule
    never runs backwards (overnight runs).

Evidence rule (contract docstring)
    * train route stop: an actual time counts as ``reported=True`` only if the stop's
      ``provenance`` (or ``arrivalProvenance``/``departureProvenance``) is ``"observed"``.
      Actual times with any other provenance are kept with ``reported=False``.
      Expected/scheduled times are never written as observations.
    * station board: rows with ``live.type`` ``at-station`` (ARR) / ``departed`` (DEP) are
      reported; occurred_at = recorded time if given (quality 1.0), else scheduled + delay
      (quality 0.5).
    * ``currentLocation`` becomes one POS row with ``reported=False``.

Point in time: available_at = response ``lastUpdatedAt`` (station boards have none, so
``meta.timestamp``, else fetched_at), clamped to >= occurred_at; ingested_at = fetched_at.
Non-halting stops (``isHalt: false``) produce PASS events instead of ARR/DEP.
"""
from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any

import polars as pl

from tle.core.ids import event_id, normalise_train_no, run_id
from tle.core.schema import TABLES
from tle.ingest.base import EventBatch
from tle.live.contract import SOURCE

log = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
_HHMM = re.compile(r"^\s*(\d{1,2}):(\d{2})(?::(\d{2}))?\s*$")
_OBSERVED = "observed"
_EXC_KIND = {
    "cancelled": "cancelled", "canceled": "cancelled", "cancellation": "cancelled",
    "fully_cancelled": "cancelled", "full_cancellation": "cancelled",
    "diverted": "diverted", "diversion": "diverted",
}

__all__ = ["parse_train_live", "parse_station_live", "boards_seen", "IST"]


# ---------------------------------------------------------------- small tolerant helpers
def _str(v: Any) -> str | None:
    if v is None or isinstance(v, (dict, list)):
        return None
    s = str(v).strip()
    return s or None


def _code(v: Any) -> str | None:
    s = _str(v)
    return s.upper() if s else None


def _int(v: Any) -> int | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return int(round(f)) if f == f and abs(f) < 1e9 else None


def _float(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def _dict(v: Any) -> dict:
    return v if isinstance(v, dict) else {}


def _date(v: Any) -> date | None:
    s = _str(v)
    if not s:
        return None
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return None


def _aware_utc(dt: datetime) -> datetime:
    if not isinstance(dt, datetime) or dt.tzinfo is None:
        raise ValueError("fetched_at must be a timezone-aware datetime")
    return dt.astimezone(timezone.utc)


def _parse_iso(v: Any) -> datetime | None:
    """ISO 8601 (offset or 'Z'; naive = IST) -> aware UTC. None if not parseable."""
    s = _str(v)
    if not s or ("T" not in s and " " not in s):
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    return dt.astimezone(timezone.utc)


def _hhmm(v: Any) -> tuple[int, int, int] | None:
    s = _str(v)
    m = _HHMM.match(s) if s else None
    if not m:
        return None
    h, mi, se = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
    if h > 23 or mi > 59 or se > 59:
        return None
    return h, mi, se


def _ist_at(start: date, day_offset: int, hms: tuple[int, int, int]) -> datetime:
    d = start + timedelta(days=day_offset)
    return datetime(d.year, d.month, d.day, *hms, tzinfo=IST).astimezone(timezone.utc)


def _day_offset(day: Any) -> int | None:
    """1-based RailRadar day number -> 0-based offset from startDate."""
    n = _int(day)
    if n is None:
        return None
    return max(n - 1, 0)


def _sched_time(v: Any, day: Any, start: date, prev: datetime | None) -> datetime | None:
    """Scheduled stop time: ISO wins; else HH:MM + day; with no day, never before `prev`."""
    iso = _parse_iso(v)
    if iso is not None:
        return iso
    hms = _hhmm(v)
    if hms is None:
        return None
    off = _day_offset(day)
    if off is not None:
        return _ist_at(start, off, hms)
    off = 0 if prev is None else max((prev.astimezone(IST).date() - start).days, 0)
    t = _ist_at(start, off, hms)
    while prev is not None and t < prev and off < 7:
        off += 1
        t = _ist_at(start, off, hms)
    return t


def _actual_time(v: Any, day: Any, start: date, ref: datetime | None) -> datetime | None:
    """Actual time: ISO wins; HH:MM + day; with no day, the IST day nearest to `ref`."""
    iso = _parse_iso(v)
    if iso is not None:
        return iso
    hms = _hhmm(v)
    if hms is None:
        return None
    off = _day_offset(day)
    if off is not None:
        return _ist_at(start, off, hms)
    if ref is None:
        return None
    base = (ref.astimezone(IST).date() - start).days
    cands = [_ist_at(start, base + k, hms) for k in (-1, 0, 1) if base + k >= 0]
    return min(cands, key=lambda t: abs((t - ref).total_seconds())) if cands else None


def _ms(dt: datetime) -> int:
    return int(round(dt.timestamp() * 1000))


def _envelope(payload: Any) -> tuple[dict | None, dict]:
    """-> (data, meta). data is None for error bodies / junk."""
    if not isinstance(payload, dict) or payload.get("success") is False:
        return None, {}
    meta = _dict(payload.get("meta"))
    data = payload.get("data") if "data" in payload else payload
    return (data if isinstance(data, dict) else None), meta


def _kind(v: Any) -> str | None:
    s = _str(v)
    if not s:
        return None
    return _EXC_KIND.get(re.sub(r"[\s\-]+", "_", s.lower()))


def _frame(rows: list[dict], table: str) -> pl.DataFrame:
    return pl.DataFrame(rows, schema=TABLES[table], orient="row") if rows else pl.DataFrame(
        schema=TABLES[table]
    )


def _finish(batch: EventBatch, sched: list[dict], obs: list[dict], exc: list[dict]) -> EventBatch:
    seen: set[str] = set()
    uniq = []
    for r in obs:
        if r["event_id"] not in seen:
            seen.add(r["event_id"])
            uniq.append(r)
    batch.put("schedule_rev", _frame(sched, "schedule_rev"))
    batch.put("observation", _frame(uniq, "observation").sort("run_id", "seq", "event", "occurred_at"))
    seen_exc: set[tuple] = set()
    uexc = []
    for r in exc:
        k = (r["run_id"], r["kind"], r["from_seq"], r["to_seq"])
        if k not in seen_exc:
            seen_exc.add(k)
            uexc.append(r)
    batch.put("exception", _frame(uexc, "exception"))
    return batch


def _obs_row(
    *, rid: str, service_date: date, seq: int, station: str | None, event: str,
    occurred: datetime, available: datetime, ingested: datetime, reported: bool,
    quality: float | None, delay: int | None, platform: str | None,
    lat: float | None = None, lon: float | None = None,
) -> dict:
    return {
        "event_id": event_id(SOURCE, rid, seq, event, _ms(occurred)),
        "source": SOURCE, "run_id": rid, "service_date": service_date, "seq": seq,
        "station": station, "event": event, "occurred_at": occurred,
        "available_at": max(available, occurred), "availability": "measured",
        "ingested_at": ingested, "reported": reported, "quality": quality,
        "delay_min": delay, "platform": platform, "lat": lat, "lon": lon,
    }


def _delay(explicit: Any, actual: datetime | None, sched: datetime | None) -> int | None:
    d = _int(explicit)
    if d is not None:
        return d
    if actual is not None and sched is not None:
        return int(round((actual - sched).total_seconds() / 60))
    return None


# ---------------------------------------------------------------- train live
def parse_train_live(payload: dict, *, fetched_at: datetime) -> EventBatch:
    """GET /v1/trains/{number}/live -> schedule_rev, observation (+POS), exception."""
    ingested = _aware_utc(fetched_at)
    batch = EventBatch(source=SOURCE)
    data, meta = _envelope(payload)
    if data is None:
        return _finish(batch, [], [], [])
    train = _dict(data.get("train"))
    train_raw = _str(data.get("trainNumber")) or _str(train.get("number"))
    start = _date(data.get("startDate"))
    if not train_raw or start is None:
        log.info("railradar train_live: no trainNumber/startDate; empty batch")
        return _finish(batch, [], [], [])
    tno = normalise_train_no(train_raw)
    rid = run_id(tno, start)
    updated = _parse_iso(data.get("lastUpdatedAt")) or _parse_iso(meta.get("timestamp")) or ingested
    name = _str(data.get("trainName")) or _str(train.get("name"))
    category = _str(train.get("category")) or _str(train.get("type"))

    stops = [s for s in (data.get("route") or []) if isinstance(s, dict) and _int(s.get("sequence")) is not None]
    stops.sort(key=lambda s: _int(s.get("sequence")))
    # Halts only: NTES (the model's training data) numbers halts, RailRadar numbers every
    # station on the route. Non-halting stops carry no ARR/DEP evidence the model can use;
    # tle.live.align renumbers the halts 1..N to match NTES before the lake write.
    stops = [s for s in stops if s.get("isHalt") is not False]
    sched: list[dict] = []
    obs: list[dict] = []
    station_seq: dict[str, int] = {}
    prev: datetime | None = None
    for i, s in enumerate(stops):
        seq = _int(s["sequence"])
        station = _code(s.get("stationCode"))
        if station and station not in station_seq:
            station_seq[station] = seq
        sa = _sched_time(s.get("scheduledArrival"), s.get("arrivalDay"), start, prev)
        prev = sa or prev
        sd = _sched_time(s.get("scheduledDeparture"), s.get("departureDay"), start, prev)
        prev = sd or prev
        kind = "origin" if i == 0 else ("terminus" if i == len(stops) - 1 else "passenger")
        sched.append({
            "run_id": rid, "train_no": tno, "service_date": start, "seq": seq, "station": station,
            "sched_arr": sa, "sched_dep": sd, "stop_kind": kind, "train_name": name,
            "category": category, "source": SOURCE,
        })

        halt = s.get("isHalt") is not False
        prov = (_str(s.get("provenance")) or "").lower()
        platform = _str(s.get("platform"))
        aa = _actual_time(s.get("actualArrival"), s.get("actualArrivalDay"), start, sa or sd)
        ad = _actual_time(s.get("actualDeparture"), s.get("actualDepartureDay"), start, sd or sa)
        legs = [
            ("ARR", aa, sa, (_str(s.get("arrivalProvenance")) or prov).lower(), s.get("delayArrival")),
            ("DEP", ad, sd, (_str(s.get("departureProvenance")) or prov).lower(), s.get("delayDeparture")),
        ]
        if not halt:  # one PASS per non-halting stop; prefer the departure time
            legs = [("PASS", *legs[1][1:])] if ad is not None else [("PASS", *legs[0][1:])]
        for event, actual, sch, p, dly in legs:
            if actual is None:
                continue
            observed = p == _OBSERVED
            obs.append(_obs_row(
                rid=rid, service_date=start, seq=seq, station=station, event=event,
                occurred=actual, available=updated, ingested=ingested, reported=observed,
                quality=1.0 if observed else 0.5, delay=_delay(dly, actual, sch), platform=platform,
            ))

    cl = _dict(data.get("currentLocation"))
    cl_seq = _int(cl.get("sequence"))
    if cl_seq is not None:
        obs.append(_obs_row(
            rid=rid, service_date=start, seq=cl_seq, station=_code(cl.get("stationCode")), event="POS",
            occurred=updated, available=updated, ingested=ingested, reported=False, quality=None,
            delay=_int(cl.get("delayMinutes")), platform=None,
            lat=_float(cl.get("lat", cl.get("latitude"))),
            lon=_float(cl.get("lng", cl.get("lon", cl.get("longitude")))),
        ))

    exc: list[dict] = []
    for e in data.get("exceptions") or []:
        if not isinstance(e, dict):
            continue
        kind = _kind(e.get("type") or e.get("kind") or e.get("status"))
        if kind is None:
            continue
        exc.append({
            "run_id": rid, "service_date": start, "kind": kind,
            "from_seq": _exc_seq(e, "from", station_seq), "to_seq": _exc_seq(e, "to", station_seq),
            "available_at": updated, "source": SOURCE,
        })
    if _kind(data.get("status")) == "cancelled" and not any(r["kind"] == "cancelled" for r in exc):
        exc.append({"run_id": rid, "service_date": start, "kind": "cancelled", "from_seq": None,
                    "to_seq": None, "available_at": updated, "source": SOURCE})
    return _finish(batch, sched, obs, exc)


def _exc_seq(e: dict, side: str, station_seq: dict[str, int]) -> int | None:
    """from/to sequence of an exception item; station codes resolved against the route."""
    for k in (f"{side}Sequence", f"{side}Seq"):
        n = _int(e.get(k))
        if n is not None:
            return n
    sub = e.get(side)
    if isinstance(sub, dict):
        n = _int(sub.get("sequence"))
        if n is not None:
            return n
        code = _code(sub.get("code") or sub.get("stationCode"))
    else:
        code = _code(sub) or _code(e.get(f"{side}Station")) or _code(e.get(f"{side}StationCode"))
    return station_seq.get(code) if code else None


# ---------------------------------------------------------------- station board
def _board_rows(data: dict) -> list[dict]:
    return [r for r in (data.get("trains") or []) if isinstance(r, dict)]


def _row_run(row: dict) -> tuple[str, date] | None:
    number = _str(_dict(row.get("train")).get("number"))
    start = _date(_dict(row.get("live")).get("startDate"))
    if not number or start is None:
        return None
    return normalise_train_no(number), start


def boards_seen(payload: dict) -> list[tuple[str, date]]:
    """(train_no, start_date) of every run on a station board, deduped, in board order."""
    data, _ = _envelope(payload)
    if data is None:
        return []
    out: list[tuple[str, date]] = []
    for row in _board_rows(data):
        r = _row_run(row)
        if r is not None and r not in out:
            out.append(r)
    return out


def parse_station_live(payload: dict, *, fetched_at: datetime) -> EventBatch:
    """GET /v1/stations/{code}/live -> observation (at-station ARR / departed DEP), exception."""
    ingested = _aware_utc(fetched_at)
    batch = EventBatch(source=SOURCE)
    data, meta = _envelope(payload)
    if data is None:
        return _finish(batch, [], [], [])
    board_station = _code(_dict(data.get("station")).get("code"))
    updated = (_parse_iso(data.get("lastUpdatedAt")) or _parse_iso(meta.get("timestamp"))
               or ingested)
    obs: list[dict] = []
    exc: list[dict] = []
    for row in _board_rows(data):
        run = _row_run(row)
        if run is None:
            continue
        tno, start = run
        rid = run_id(tno, start)
        stop, live = _dict(row.get("stop")), _dict(row.get("live"))
        ltype = (_str(live.get("type")) or "").lower()
        if ltype == "cancelled":
            exc.append({"run_id": rid, "service_date": start, "kind": "cancelled", "from_seq": None,
                        "to_seq": None, "available_at": updated, "source": SOURCE})
            continue
        if ltype not in ("at-station", "departed"):
            continue  # upcoming / not-started / scheduled: expected times only, never evidence
        seq = _int(stop.get("sequence"))
        if seq is None:
            continue
        station = _code(stop.get("stationCode")) or board_station
        sa = _sched_time(stop.get("arrival"), stop.get("day"), start, None)
        sd = _sched_time(stop.get("departure"), stop.get("day"), start, sa)
        if sa is not None and sd is not None and sd < sa:  # `day` is the arrival day; 23:55 -> 00:05
            sd += timedelta(days=1)
        delay = _int(live.get("delayMinutes"))
        if ltype == "at-station":
            event, sched = "ARR", sa
            recorded = (_parse_iso(live.get("actualArrival")) or _parse_iso(live.get("arrivedAt"))
                        or _parse_iso(stop.get("actualArrival")))
        else:
            event, sched = ("DEP" if stop.get("isHalt") is not False else "PASS"), sd
            recorded = (_parse_iso(live.get("departedAt")) or _parse_iso(row.get("departedAt"))
                        or _parse_iso(live.get("actualDeparture")) or _parse_iso(stop.get("actualDeparture")))
        if recorded is not None:
            # RailRadar docs: departedAt may itself be scheduled + delay when nothing was
            # recorded, so a board time is never treated as a full-quality observation.
            occurred, quality = recorded, 0.8
        elif sched is not None:
            occurred, quality = sched + timedelta(minutes=delay or 0), 0.5
        else:
            continue
        obs.append(_obs_row(
            rid=rid, service_date=start, seq=seq, station=station, event=event, occurred=occurred,
            available=updated, ingested=ingested, reported=True, quality=quality,
            delay=delay if delay is not None else _delay(None, recorded, sched),
            platform=_str(stop.get("platform")),
        ))
    return _finish(batch, [], obs, exc)
