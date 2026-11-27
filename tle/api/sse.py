"""Server-sent events for a replay session (design §12, §15).

Every tick (1 s wall by default) the stream:
  * emits `clock` with the session's simulated time (no `id:` — clock ticks are not buffered),
  * computes `corridor_runs` at that time (in a threadpool: engine calls are sync/CPU-bound),
  * for each run whose (tier, next_eta to the minute, status, delay) changed since the last
    tick for this client, emits `run.status` (new / left / status change),
    `freshness.changed` (tier change) and/or `forecast.revised` (ETA or delay change),
    each with a session-wide `id:` and stored in the session's 500-event ring buffer.
A reconnect with `Last-Event-ID: n` first replays buffered events with id > n and then
continues from the session's latest state; if the buffer no longer covers n, the client gets
a full `run.status` snapshot instead. A `: heartbeat` comment is sent every 15 s.

If the session has alert subscriptions (tle/rider/alerts.py, app.state.alerts), each tick also
calls `AlertService.evaluate(session, at)` and emits one `alert` event per fired AlertEvent
(payload = the AlertEvent), with an `id:` in the same ring buffer.

Crowd reports (C30): if `app.state.crowd` exists, each tick first runs the official-arrival
check for this session's pending reports (only when there are some), then emits one
`crowd.report` event (payload = CrowdReport) for every report submitted from this session, or
whose status changed (crowd/official corroboration), since the stream's cursor, limited to the
stream's stations. Ids come from the same ring buffer, so `Last-Event-ID` resume covers them.

Stream status vocabulary (payload.status): "running" | "exception" (tier EXCEPTION) |
"left" (no longer on the requested corridor stretch).
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime

from fastapi import Request
from starlette.concurrency import run_in_threadpool

from tle.api.replay import Session
from tle.serve.contract import RunSummary, StreamEvent


def _key(s: RunSummary) -> tuple:
    eta = s.next_eta.strftime("%Y-%m-%dT%H:%M:00Z") if s.next_eta else None
    status = "exception" if s.tier == "EXCEPTION" else "running"
    delay = None if s.delay_min is None else round(s.delay_min)
    return (s.tier, eta, status, delay)


def _frame(event: str, data: str, eid: int | None = None) -> str:
    head = f"id: {eid}\n" if eid is not None else ""
    return f"{head}event: {event}\ndata: {data}\n\n"


def _event(type_: str, at: datetime, run_id: str | None, payload: dict) -> str:
    return StreamEvent(type=type_, at=at, run_id=run_id, payload=payload).model_dump_json()


def diff_events(prev: dict[str, tuple], runs: list[RunSummary], at: datetime) -> list[tuple[str, str]]:
    """(event name, JSON data) for every change between `prev` keys and `runs`."""
    out: list[tuple[str, str]] = []
    seen = set()
    for s in runs:
        seen.add(s.run_id)
        k = _key(s)
        summary = s.model_dump(mode="json")
        old = prev.get(s.run_id)
        if old is None:
            out.append(("run.status", _event("run.status", at, s.run_id,
                                             {"status": k[2], "new": True, "summary": summary})))
            continue
        if old == k:
            continue
        if old[2] != k[2]:
            out.append(("run.status", _event("run.status", at, s.run_id,
                                             {"status": k[2], "from": old[2], "summary": summary})))
        if old[0] != k[0]:
            out.append(("freshness.changed", _event("freshness.changed", at, s.run_id,
                                                    {"from": old[0], "to": k[0], "summary": summary})))
        if old[1] != k[1] or old[3] != k[3]:
            out.append(("forecast.revised", _event(
                "forecast.revised", at, s.run_id,
                {"next_eta": summary["next_eta"], "prev_next_eta": old[1], "delay_min": s.delay_min,
                 "prev_delay_min": old[3], "to_station": s.to_station, "summary": summary})))
    for run_id in prev:
        if run_id not in seen:
            out.append(("run.status", _event("run.status", at, run_id, {"status": "left"})))
    return out


async def event_stream(request: Request, sess: Session, stations: list[str],
                       last_event_id: int | None, *, tick_s: float = 1.0,
                       heartbeat_s: float = 15.0, max_ticks: int | None = None):
    engine = request.app.state.engine
    skey = tuple(stations)
    prev: dict[str, tuple] = {}
    yield "retry: 3000\n\n"
    if last_event_id is not None:
        items, covered = sess.since(last_event_id)
        for eid, ev, data in items:
            yield _frame(ev, data, eid)
        if covered:
            prev = dict(sess.snapshots.get(skey, {}))
    ckey = ("crowd.cursor", skey)           # per-session crowd feed cursor (survives reconnects)
    last_beat = time.monotonic()
    ticks = 0
    while True:
        if await request.is_disconnected():
            break
        sess.touch()
        at = sess.clock.now()
        yield _frame("clock", _event("clock", at, None, {
            "speed": sess.clock.speed, "paused": sess.clock.paused}))
        runs = await run_in_threadpool(engine.corridor_runs, stations, at)
        for ev, data in diff_events(prev, runs, at):
            yield _frame(ev, data, sess.push(ev, data))
        prev = {s.run_id: _key(s) for s in runs}
        sess.snapshots[skey] = dict(prev)
        alerts = getattr(request.app.state, "alerts", None)     # C20: rider alerts
        if alerts is not None and alerts.has_subscriptions(sess.id):
            for a in await run_in_threadpool(alerts.evaluate, sess.id, at):
                data = _event("alert", at, a.run_id, a.model_dump(mode="json"))
                yield _frame("alert", data, sess.push("alert", data))
        crowd = getattr(request.app.state, "crowd", None)      # C30: crowd.report events
        if crowd is not None:
            if crowd.has_pending(sess.id):
                await run_in_threadpool(crowd.check_official, at, sess.id)
            cur, reports = crowd.changes_since(sess.snapshots.get(ckey, 0), sess.id, stations)
            sess.snapshots[ckey] = cur
            for r in reports:
                data = _event("crowd.report", at, r.run_id, r.model_dump(mode="json"))
                yield _frame("crowd.report", data, sess.push("crowd.report", data))
        ticks += 1
        if max_ticks is not None and ticks >= max_ticks:
            break
        if time.monotonic() - last_beat >= heartbeat_s:
            yield ": heartbeat\n\n"
            last_beat = time.monotonic()
        await asyncio.sleep(tick_s)
