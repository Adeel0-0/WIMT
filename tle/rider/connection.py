"""Connection engine (card C19, design §11).

    assess(engine, ConnectionRequest(...), at)          -> ConnectionView
    candidates(engine, run_id, station, at)              -> list[Backup]

Rules (contract docstring is binding):
  * Success means D_out - A_in - W >= 0 with both trains serving `station`.
  * Inbound arrival at `station`: the engine's StopForecast window (point = eta when there is no
    window), clamped to >= `at` while not yet arrived; a reported arrival is a point.
  * Outbound departure at `station`:
      - reported departure -> point;
      - forecast at the station -> lo = max(sched_dep, arr_lo + 1 min),
                                   hi = max(sched_dep, arr_hi + scheduled dwell);
      - origin at `station` or no evidence yet -> sched_dep + historical departure delay
        p10/p90 for (train, station) on TRAINING days (tle.rider.paired), else sched_dep point.
  * Margins: worst = dep_lo - arr_hi - walk, best = dep_hi - arr_lo - walk (minutes); label from
    the user-owned policy.classify_connection. Tier = worse of the two trains' freshness for the
    information actually used; DARK/EXCEPTION -> "unknown" unless reported times already decide it.
  * A probability is shown only from paired history (>= 10 past days, same station, same two
    trains, reported times); otherwise basis="margins" and no probability.
  * Backups: timetable departures from `station` after arr_hi + walk (within 3 h) that call at
    any of the outbound's next 3 stations, earliest first.
Errors: KeyError (unknown run) and ValueError (train does not serve the station, bad input)
propagate from here so the API maps them to 404 / 422.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone

from tle.rider import paired as P
from tle.rider.contract import Backup, ConnectionRequest, ConnectionView
from tle.rider.policy import classify_connection
from tle.serve.contract import RunView, StopView, StopForecast, Tier

IST = timezone(timedelta(hours=5, minutes=30))
MIN_DWELL = timedelta(minutes=1)
BACKUP_SPAN = timedelta(hours=3)
N_NEXT = 3
MAX_BACKUPS = 5
MAX_CANDIDATES = 20
TIER_RANK: dict[str, int] = {"FRESH": 0, "AGING": 1, "STALE": 2, "DARK": 3, "EXCEPTION": 4}
_AUTO = object()


def _utc(t: datetime) -> datetime:
    return t.replace(tzinfo=UTC) if t.tzinfo is None else t.astimezone(UTC)


def _ist(t: datetime | None) -> str:
    return "--:--" if t is None else _utc(t).astimezone(IST).strftime("%H:%M")


def _mins(td: timedelta) -> float:
    return td.total_seconds() / 60.0


def _span(lo: datetime | None, hi: datetime | None) -> str:
    if lo is None:
        return "--:--"
    return _ist(lo) if hi is None or _ist(lo) == _ist(hi) else f"{_ist(lo)}–{_ist(hi)}"


@dataclass
class _Side:
    lo: datetime | None = None
    hi: datetime | None = None
    kind: str = "none"            # actual | forecast | history | schedule | none
    tier: Tier | None = None      # None = does not affect the connection's tier
    fc: StopForecast | None = None
    sched: datetime | None = None
    note: str = ""
    n_hist: int = 0
    extra: dict = field(default_factory=dict)


def _stop(rv: RunView, station: str, need: str) -> StopView:
    for s in rv.stops:
        if s.station == station:
            if need == "arr" and s.sched_arr is None and s.actual_arr is None:
                continue
            if need == "dep" and s.sched_dep is None and s.actual_dep is None:
                continue
            return s
    word = "arrive at" if need == "arr" else "depart from"
    raise ValueError(f"train {rv.train_no} ({rv.run_id}) does not {word} {station}")


# ---------------------------------------------------------------------- the two sides
def _arrival(rv: RunView, st: StopView, at: datetime) -> _Side:
    sd = _Side(sched=st.sched_arr)
    if rv.status in ("cancelled", "diverted"):
        sd.tier, sd.note = "EXCEPTION", rv.status
        return sd
    if st.actual_arr is not None:
        sd.lo = sd.hi = _utc(st.actual_arr)
        sd.kind, sd.tier = "actual", "FRESH"
        return sd
    if st.status == "passed":            # past the station without an arrival report
        t = st.actual_dep or (rv.evidence.at if rv.evidence else None) or at
        sd.lo = sd.hi = _utc(t)
        sd.kind, sd.tier, sd.note = "actual", "FRESH", "passed"
        return sd
    fc = st.forecast
    sd.fc = fc
    if fc is None:
        sd.tier, sd.note = "DARK", ("not started" if rv.status == "not_started" else "no forecast")
        return sd
    if fc.eta is None:
        sd.tier, sd.note = fc.tier, ("cancelled" if fc.tier == "EXCEPTION" else "no recent reports")
        return sd
    lo, hi = (fc.window.lo, fc.window.hi) if fc.window else (fc.eta, fc.eta)
    sd.lo, sd.hi = max(_utc(lo), at), max(_utc(hi), at)   # not arrived yet: cannot be earlier than now
    sd.kind, sd.tier = "forecast", fc.tier
    if fc.window is None:
        sd.note = "no calibrated window"
    return sd


def _departure(rv: RunView, st: StopView, at: datetime, ph: P.PairedHistory | None) -> _Side:
    sdep = st.sched_dep
    sd = _Side(sched=sdep)
    if rv.status in ("cancelled", "diverted"):
        sd.tier, sd.note = "EXCEPTION", rv.status
        return sd
    if st.actual_dep is not None:
        sd.lo = sd.hi = _utc(st.actual_dep)
        sd.kind, sd.tier = "actual", "FRESH"
        return sd
    at_platform = st.actual_arr is not None and (rv.evidence is None or rv.evidence.seq <= st.seq)
    if st.status == "passed" and not at_platform:     # gone, departure time not reported
        hi = _utc(rv.evidence.at) if rv.evidence else at
        lo = min(_utc(st.actual_arr or sdep or hi), hi)
        sd.lo, sd.hi, sd.kind, sd.tier, sd.note = lo, hi, "actual", "FRESH", "departed (time not reported)"
        return sd
    if sdep is None:
        raise ValueError(f"train {rv.train_no} has no departure from {st.station}")
    dwell = (sdep - st.sched_arr) if st.sched_arr is not None else MIN_DWELL
    dwell = max(dwell, MIN_DWELL)
    if at_platform:                      # arrived, departure not reported yet
        a = _utc(st.actual_arr)
        sd.lo, sd.hi = max(sdep, a + MIN_DWELL), max(sdep, a + dwell)
        sd.kind, sd.tier, sd.note = "forecast", "FRESH", "at the station"
        return sd
    originates = st.sched_arr is None or st.seq == 1
    if originates or rv.status == "not_started" or rv.evidence is None:
        q = ph.dep_quantiles(rv.train_no, st.station) if ph is not None else None
        if q is not None:
            sd.lo = max(sdep, sdep + timedelta(minutes=q.p10))
            sd.hi = max(sdep, sdep + timedelta(minutes=q.p90))
            sd.kind, sd.n_hist = "history", q.n
        else:
            sd.lo = sd.hi = sdep
            sd.kind = "schedule"
        return sd
    fc = st.forecast
    sd.fc = fc
    if fc is None or fc.eta is None:
        sd.tier = fc.tier if fc is not None else "DARK"
        sd.note = "cancelled" if sd.tier == "EXCEPTION" else "no recent reports"
        return sd
    alo, ahi = (fc.window.lo, fc.window.hi) if fc.window else (fc.eta, fc.eta)
    sd.lo, sd.hi = max(sdep, _utc(alo) + MIN_DWELL), max(sdep, _utc(ahi) + dwell)
    sd.kind, sd.tier = "forecast", fc.tier
    return sd


# ---------------------------------------------------------------------- timetable lookups
def _later_stations(stops, seq: int) -> list[str]:
    return [s for q, s in stops if q > seq]


def _departures(engine, station: str, t0: datetime, t1: datetime, ref_at: datetime):
    """Timetable departures from `station` with t0 <= sched_dep <= t1:
    [(run_id, train_no, sched_dep, later_stations)]. Cancelled/diverted runs are skipped."""
    out = []
    state = getattr(engine, "state", None)
    if state is not None and hasattr(state, "by_station"):       # LakeEngine: schedule tables
        import polars as pl  # noqa: PLC0415
        g = state.by_station.get(station)
        if g is None:
            raise KeyError(f"unknown station {station!r}")
        rows = g.filter(pl.col("sched_dep").is_not_null()
                        & pl.col("sched_dep").is_between(t0, t1)).sort("sched_dep", "run_id")
        stops_of = getattr(engine, "_stops", None) or state.stops
        for rid, seq, sdep in rows.select("run_id", "seq", "sched_dep").iter_rows():
            meta = state.runs.get(rid)
            if meta is None or meta.exception in ("cancelled", "diverted"):
                continue
            stops = [(s["seq"], s["station"]) for s in stops_of(rid)]
            out.append((rid, meta.train_no, _utc(sdep), _later_stations(stops, seq)))
        return out
    # Generic ServeEngine (e.g. FakeEngine): board rows around the window, schedule from run_view.
    window = int(_mins(t1 - ref_at)) + 60
    seen = set()
    for row in engine.station_board(station, ref_at, max(window, 60)):
        if row.run_id in seen:
            continue
        seen.add(row.run_id)
        rv = engine.run_view(row.run_id, ref_at)
        if rv.status in ("cancelled", "diverted"):
            continue
        for s in rv.stops:
            if s.station == station and s.sched_dep is not None and t0 <= _utc(s.sched_dep) <= t1:
                stops = [(x.seq, x.station) for x in rv.stops]
                out.append((rv.run_id, rv.train_no, _utc(s.sched_dep), _later_stations(stops, s.seq)))
                break
    return sorted(out, key=lambda r: (r[2], r[0]))


def backups(engine, station: str, after: datetime, next_stations: list[str], exclude: set[str],
            ref_at: datetime, limit: int = MAX_BACKUPS) -> list[Backup]:
    want = list(next_stations[:N_NEXT])
    if not want:
        return []
    out = []
    for rid, tno, sdep, later in _departures(engine, station, after, after + BACKUP_SPAN, ref_at):
        if rid in exclude:
            continue
        reaches = [s for s in want if s in later]
        if reaches:
            out.append(Backup(run_id=rid, train_no=tno, sched_dep=sdep, reaches=reaches))
    out.sort(key=lambda b: (b.sched_dep, b.run_id))
    return out[:limit]


def candidates(engine, run_id: str, station: str, at: datetime) -> list[Backup]:
    """Outbound trains leaving `station` in the 3 h after the inbound can be there."""
    at = _utc(at)
    station = station.upper()
    rv = engine.run_view(run_id, at)
    st = _stop(rv, station, "arr")
    arr = _arrival(rv, st, at)
    t0 = max(at, arr.lo or (_utc(st.sched_arr) if st.sched_arr else at))
    out = []
    for rid, tno, sdep, later in _departures(engine, station, t0, t0 + BACKUP_SPAN, at):
        if rid == run_id:
            continue
        out.append(Backup(run_id=rid, train_no=tno, sched_dep=sdep, reaches=later[:N_NEXT]))
    return out[:MAX_CANDIDATES]


# ---------------------------------------------------------------------- assess
def _worse(*tiers: Tier | None) -> Tier:
    ts = [t for t in tiers if t is not None]
    return max(ts, key=TIER_RANK.__getitem__) if ts else "FRESH"


def assess(engine, req: ConnectionRequest, at: datetime, paired=_AUTO) -> ConnectionView:
    at = _utc(at)
    station = req.station.strip().upper()
    if req.walk_min < 0:
        raise ValueError("walk_min must be >= 0")
    if req.inbound_run_id == req.outbound_run_id:
        raise ValueError("inbound and outbound must be different runs")
    rin = engine.run_view(req.inbound_run_id, at)
    rout = engine.run_view(req.outbound_run_id, at)
    sin, sout = _stop(rin, station, "arr"), _stop(rout, station, "dep")
    ph = P.for_engine(engine) if paired is _AUTO else paired
    a = _arrival(rin, sin, at)
    d = _departure(rout, sout, at, ph)
    if d.kind != "actual" and d.lo is not None:   # not reported gone: it cannot leave before now
        d.lo, d.hi = max(d.lo, at), max(d.hi, at)
    walk = timedelta(minutes=req.walk_min)

    worst = best = None
    if a.lo is not None and d.lo is not None:
        worst = round(_mins(d.lo - a.hi - walk), 1)
        best = round(_mins(d.hi - a.lo - walk), 1)
    tier = _worse(a.tier, d.tier)
    out_gone = d.kind == "actual"
    decided = (a.kind == "actual" and out_gone) or (out_gone and best is not None and best < 0)
    gone_first = out_gone and a.kind != "actual" and d.hi is not None and d.hi <= at

    basis, rate, n, po = "margins", None, None, None
    if ph is not None:
        po = ph.paired(rin.train_no, rout.train_no, station,
                       P.day_offset(rin.service_date, rout.service_date), req.walk_min)
        if po is not None:
            basis, rate, n = "paired_history", round(po.rate, 3), po.n

    if decided:                     # both times known: history is irrelevant
        label = classify_connection(worst, best)
    elif gone_first:                # outbound left before the inbound arrived (inbound has no ETA)
        label = "missed"
    elif tier in ("DARK", "EXCEPTION"):
        label = "unknown"
    else:
        label = classify_connection(worst, best, paired_rate=rate, paired_n=n)

    bks: list[Backup] = []
    after = (a.hi or (_utc(a.sched) if a.sched else None))
    if after is not None:
        nxt = [s.station for s in rout.stops if s.seq > sout.seq][:N_NEXT]
        bks = backups(engine, station, max(after + walk, at), nxt,
                      {rin.run_id, rout.run_id}, at)

    text = _explain(rin, rout, station, req.walk_min, a, d, worst, best, label, decided or gone_first, po)
    return ConnectionView(
        station=station, walk_min=req.walk_min, inbound=a.fc if a.kind == "forecast" else None,
        outbound_dep_lo=d.lo, outbound_dep_hi=d.hi,
        outbound_sched_dep=_utc(sout.sched_dep) if sout.sched_dep else None,
        margin_worst_min=worst, margin_best_min=best, label=label, basis=basis,
        paired_success_rate=rate, paired_n=n, tier=tier, backups=bks, explanation=text)


# ---------------------------------------------------------------------- explanation
def _in_phrase(t: str, st: str, a: _Side) -> str:
    if a.kind == "actual":
        return f"{t} reached {st} at {_ist(a.lo)} IST" if a.note != "passed" else f"{t} has already passed {st}"
    if a.kind == "forecast":
        return f"{t} is expected at {st} {_span(a.lo, a.hi)} IST"
    if a.tier == "EXCEPTION":
        return f"{t} is {a.note}"
    why = "has not started" if a.note == "not started" else "has no recent reports"
    return f"{t} {why} (timetabled at {st} {_ist(a.sched)} IST), so there is no ETA"


def _out_phrase(t: str, d: _Side) -> str:
    if d.kind == "actual":
        return f"{t} left at {_ist(d.hi)} IST" if d.note == "" else f"{t} has already left"
    if d.kind == "forecast":
        return f"{t} should leave {_span(d.lo, d.hi)} IST"
    if d.kind == "history":
        return (f"{t} is timetabled at {_ist(d.sched)} IST and usually leaves {_span(d.lo, d.hi)} IST "
                f"(from {d.n_hist} past departures)")
    if d.kind == "schedule":
        return f"{t} is timetabled to leave at {_ist(d.sched)} IST"
    if d.tier == "EXCEPTION":
        return f"{t} is {d.note}"
    return f"{t} has no recent reports, so there is no departure estimate"


def _explain(rin, rout, st, walk, a, d, worst, best, label, decided, po) -> str:
    ti, to = rin.train_no, rout.train_no
    head = f"{_in_phrase(ti, st, a)} and {_out_phrase(to, d)}"
    if worst is not None:
        if worst == best:
            tail = f"{worst:+.0f} min after a {walk:.0f}-min walk ({label})"
        else:
            tail = f"{worst:+.0f} to {best:+.0f} min to spare after a {walk:.0f}-min walk ({label})"
        s = f"{head}, leaving {tail}"
    elif label == "missed":
        s = f"{head}, so the connection is missed"
    elif "EXCEPTION" in (a.tier, d.tier):
        s = f"{head}, so this connection will not run as planned; check the backups"
    else:
        s = f"{head}, so the connection cannot be judged yet ({label})"
    if po is not None:
        s += f"; on {po.successes} of {po.n} past days with both trains at {st} the connection was made"
    return s + "."
