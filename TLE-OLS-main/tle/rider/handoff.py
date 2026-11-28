"""Cab / food handoff (card C22, design §11). Nothing is booked or ordered, ever.

`handoff(engine, req, at)` turns the run's forecast at `station` into a suggested time and
either a prefilled link the rider opens themself (cab) or nothing (food), plus the JSON a
partner integration WOULD receive (`simulated_webhook`, HMAC-SHA256 signed with a local
secret). `simulated` is always True.

Timing rules (document of record):
* Base time at the station = reported arrival if the train already arrived, else the
  forecast ETA, else (DARK) the carry-forward / scheduled arrival, labelled in `note`.
  Cancelled/diverted runs (EXCEPTION, no ETA) -> ValueError (HTTP 422).
* Cab pickup = max(window.hi, eta) + WALK_OUT_MIN (10 min to get off, collect bags and walk
  out to the pickup point). Using the LATE edge means the cab waits for the rider rather
  than leaving before the train is in.
* Food delivery = eta: food must reach the coach during the halt, before the train leaves.
  The scheduled dwell (sched_dep - sched_arr) is reported; if < SHORT_DWELL_MIN (5 min) the
  note says so. The note also gives the early bound (window.lo) as the "be at the platform
  by" time, because the train may arrive early.

Deep link (cab only): Uber's documented universal link
  https://m.uber.com/ul/?action=setPickup&pickup[nickname]=..&pickup[formatted_address]=..
No client id, no API key, no ride request; the rider confirms in Uber themself. For food
there is no public prefilled link: deep_link is None and the note names IRCTC eCatering.

Secret: `secret` arg, else env `TLE_HANDOFF_SECRET`, else random per process.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

from tle.rider.contract import HandoffRequest, HandoffView
from tle.serve.contract import ServeEngine

WALK_OUT_MIN = 10.0
SHORT_DWELL_MIN = 5.0
SIM_NOTE = "Simulation: no order or ride is created."
SIG_HEADER = "X-TLE-Signature"
UBER_UL = "https://m.uber.com/ul/"

STATION_NAMES = {
    "NDD": "Nidadavolu Junction", "TDD": "Tadepalligudem", "EE": "Eluru",
    "BZA": "Vijayawada Junction", "TEL": "Tenali Junction", "BPP": "Bapatla",
    "CLX": "Chirala", "OGL": "Ongole",
}

_SECRET: bytes = (os.environ.get("TLE_HANDOFF_SECRET") or secrets.token_hex(32)).encode()


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _key(secret: str | bytes | None) -> bytes:
    if secret is None:
        return _SECRET
    return secret.encode() if isinstance(secret, str) else secret


def canonical(body: dict) -> bytes:
    return json.dumps(body, sort_keys=True, separators=(",", ":"), default=str).encode()


def sign(body: dict, secret: str | bytes | None = None) -> str:
    return "sha256=" + hmac.new(_key(secret), canonical(body), hashlib.sha256).hexdigest()


def verify(body: dict, signature: str | None, secret: str | bytes | None = None) -> bool:
    return bool(signature) and hmac.compare_digest(sign(body, secret), signature)


def uber_link(station: str) -> str:
    name = STATION_NAMES.get(station, station)
    params = [("action", "setPickup"), ("pickup[nickname]", f"{name} ({station})"),
              ("pickup[formatted_address]", f"{name} railway station, India")]
    qs = "&".join(f"{quote(k, safe='[]')}={quote(v, safe='')}" for k, v in params)
    return f"{UBER_UL}?{qs}"


def _hm(dt: datetime) -> str:
    return dt.strftime("%H:%M UTC")


def handoff(engine: ServeEngine, req: HandoffRequest, at: datetime,
            secret: str | bytes | None = None) -> HandoffView:
    at = _utc(req.at or at)
    station = req.station.strip().upper()
    rv = engine.run_view(req.run_id, at)                       # KeyError -> 404
    stop = next((s for s in rv.stops if s.station == station), None)
    if stop is None:
        raise KeyError(f"{station} is not a stop of {rv.run_id}")
    if rv.status in ("cancelled", "diverted"):
        raise ValueError(f"run {rv.run_id} is {rv.status}; no handoff time can be suggested")

    fc = stop.forecast
    window = (fc.window.lo, fc.window.hi) if fc and fc.window else None
    basis_note = ""
    if stop.actual_arr is not None:
        eta, basis = stop.actual_arr, "reported_arrival"
        basis_note = f"Train reported arrived at {station} at {_hm(eta)}. "
    elif fc is not None and fc.eta is not None:
        eta, basis = fc.eta, "forecast"
    elif fc is not None and fc.tier == "EXCEPTION":
        raise ValueError(f"run {rv.run_id} has no ETA ({'; '.join(fc.reasons)})")
    else:
        eta = (fc.carry_forward if fc and fc.carry_forward else None) or stop.sched_arr
        if eta is None:
            raise ValueError(f"no arrival time known for {station}")
        basis = "schedule"
        basis_note = ("No live ETA (data is dark); time is schedule + last verified delay, "
                      "check again before relying on it. ")

    dwell = ((stop.sched_dep - stop.sched_arr).total_seconds() / 60
             if stop.sched_dep and stop.sched_arr else None)
    name = STATION_NAMES.get(station, station)
    if req.kind == "cab":
        late = max(window[1], eta) if window else eta
        suggested = late + timedelta(minutes=WALK_OUT_MIN)
        deep_link = uber_link(station)
        note = (f"{basis_note}Suggested pickup {_hm(suggested)} = later of ETA and the window's "
                f"late edge + {WALK_OUT_MIN:.0f} min walk-out. The link only pre-fills the pickup "
                f"point ({name}) in Uber; you choose the time and confirm yourself. {SIM_NOTE}")
        event = "handoff.cab_pickup_suggested"
    else:
        suggested = eta
        deep_link = None
        early = window[0] if window else eta
        parts = [basis_note + f"Deliver to the coach at {name} at {_hm(suggested)} (ETA); be on "
                 f"the platform by {_hm(early)} in case the train is early."]
        if dwell is None:
            parts.append("Scheduled halt unknown; food must be handed over before the train leaves.")
        elif dwell < SHORT_DWELL_MIN:
            parts.append(f"Short halt: only {dwell:.0f} min scheduled at {station}, so the "
                         "delivery must be waiting at the coach door when the train arrives.")
        else:
            parts.append(f"Scheduled halt {dwell:.0f} min; food must arrive before the train leaves.")
        parts.append("Order through IRCTC eCatering (no link is generated here).")
        parts.append(SIM_NOTE)
        note = " ".join(parts)
        event = "handoff.food_delivery_suggested"

    body = {
        "event": event, "simulated": True, "run_id": rv.run_id, "train_no": rv.train_no,
        "station": station, "station_name": name, "suggested_time": suggested.isoformat(),
        "eta": eta.isoformat(), "basis": basis,
        "window": {"lo": window[0].isoformat(), "hi": window[1].isoformat()} if window else None,
        "tier": fc.tier if fc else rv.tier, "scheduled_dwell_min": dwell,
        "as_of": at.isoformat(),
    }
    webhook = {"headers": {SIG_HEADER: sign(body, secret), "X-TLE-Simulated": "true",
                           "Content-Type": "application/json"},
               "body": body}
    return HandoffView(kind=req.kind, station=station, suggested_time=suggested, window=window,
                       deep_link=deep_link, simulated_webhook=webhook, simulated=True, note=note)
