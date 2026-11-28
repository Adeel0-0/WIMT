"""Deterministic fake `ServeEngine` for the BZA corridor (card C16).

Used by the API tests and by the web app for local development. Everything is a pure
function of the requested instant `at`; no I/O, no randomness.

Scenario (service days 2026-11-01..2026-11-20, default replay start 06:00 UTC):
  * ~10 daily trains cross the NDD..OGL corridor between ~04:00 and ~10:30 UTC, in both
    directions, each with its own base delay and delay drift.
  * 12841 goes quiet after passing EE: its tier walks FRESH -> AGING -> STALE -> DARK.
  * 12704 stalls at a signal between BZA and TEL for 50 min: the TEL forecast becomes
    overdue (predicted arrival passed, no arrival reported) until reports resume.
  * 12077 is cancelled (EXCEPTION, no ETA).
  * `hold` always returns a 3-row hypothetical chain.

Units: "progress" is schematic minutes along a train's own route from its corridor entry;
"t" is simulated minutes since the run's scheduled corridor entry.
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from tle.serve.contract import (
    BZA_CORRIDOR, BoardRow, Contribution, CorridorStation, Evidence, ExplainView, HoldRow,
    ReplayInfo, RunSummary, RunView, StopForecast, StopView, Tier, Window, tier_for_age,
)
from tle.serve.policy import overdue_policy

OFFSETS: dict[str, float] = {"NDD": 0.0, "TDD": 25.0, "EE": 55.0, "BZA": 80.0,
                             "TEL": 115.0, "BPP": 140.0, "CLX": 165.0, "OGL": 200.0}
TOTAL = OFFSETS[BZA_CORRIDOR[-1]]
JUNCTIONS = {"BZA", "TEL"}
FIRST_DAY, LAST_DAY = date(2026, 11, 1), date(2026, 11, 20)
DEFAULT_START = datetime(2026, 11, 20, 6, 0, tzinfo=UTC)
REPORT_EVERY = 6.0          # sim minutes between position reports for a healthy train
DWELL = 2.0                 # scheduled dwell (min)
STALL_AT, STALL_FOR = 95.0, 50.0   # overdue scenario: halt at progress 95 (BZA..TEL) for 50 min
TIER_WIDEN = {"FRESH": 1.0, "AGING": 1.4, "STALE": 1.9}


@dataclass(frozen=True)
class _Spec:
    train_no: str
    name: str
    category: str
    direction: str          # "down" = NDD->OGL (corridor index increasing), "up" = OGL->NDD
    entry: str              # scheduled corridor entry, HH:MM UTC
    base: float             # delay at entry (min)
    rate: float             # delay drift per sim minute
    kind: str = "normal"    # normal | quiet | overdue | cancelled

    @property
    def entry_min(self) -> float:
        h, m = self.entry.split(":")
        return int(h) * 60 + int(m)

    @property
    def route(self) -> list[str]:
        return list(BZA_CORRIDOR) if self.direction == "down" else list(reversed(BZA_CORRIDOR))

    def prog(self, station: str) -> float:
        return OFFSETS[station] if self.direction == "down" else TOTAL - OFFSETS[station]


SPECS: list[_Spec] = [
    _Spec("17239", "Simhadri Express", "Mail/Express", "down", "03:50", 20, 0.05),
    _Spec("12711", "Pinakini Express", "Superfast", "down", "04:40", 4, 0.02),
    _Spec("12704", "Falaknuma Express", "Superfast", "down", "04:45", 5, 0.0, "overdue"),
    _Spec("12712", "Pinakini Express", "Superfast", "up", "04:55", 2, 0.01),
    _Spec("17405", "Krishna Express", "Mail/Express", "up", "05:10", 12, 0.03),
    _Spec("12841", "Coromandel Express", "Superfast", "down", "05:30", 6, 0.0, "quiet"),
    _Spec("12077", "Jan Shatabdi Express", "Shatabdi", "up", "05:40", 0, 0.0, "cancelled"),
    _Spec("12622", "Tamil Nadu Express", "Superfast", "down", "05:50", 0, -0.02),
    _Spec("22691", "Rajdhani Express", "Rajdhani", "up", "06:05", 3, 0.0),
    _Spec("67265", "Vijayawada-Ongole MEMU", "Passenger", "down", "06:20", 1, 0.04),
    _Spec("12863", "Howrah-Yesvantpur Express", "Superfast", "up", "06:30", 8, 0.02),
]
_BY_NO = {s.train_no: s for s in SPECS}


def _utc(at: datetime) -> datetime:
    return at.replace(tzinfo=UTC) if at.tzinfo is None else at.astimezone(UTC)


def _ts(base: datetime, minutes: float) -> datetime:
    return base + timedelta(seconds=round(minutes * 60))


def _ms(dt: datetime) -> int:
    return int(round(dt.timestamp() * 1000))


class _Run:
    """One (spec, service_date) evaluated lazily at simulated minutes `t`."""

    def __init__(self, spec: _Spec, d: date):
        self.spec, self.d = spec, d
        self.run_id = f"{spec.train_no}:{d.isoformat()}"
        self.start = datetime(d.year, d.month, d.day, tzinfo=UTC) + timedelta(minutes=spec.entry_min)

    # -- kinematics -------------------------------------------------------------------
    def t_of(self, at: datetime) -> float:
        return (at - self.start).total_seconds() / 60.0

    def progress(self, t: float) -> float:
        s = self.spec
        p = t * (1 - s.rate) - s.base
        if s.kind == "overdue" and p > STALL_AT:
            p = max(STALL_AT, p - STALL_FOR)
        return p

    def t_at(self, p: float) -> float:
        s = self.spec
        if s.kind == "overdue" and p > STALL_AT:
            p += STALL_FOR
        return (p + s.base) / (1 - s.rate)

    def last_report(self, t: float) -> float | None:
        """Sim minute of the last usable reported event, or None if nothing reported yet."""
        s = self.spec
        if s.kind == "cancelled":
            return None
        t_in = self.t_at(0.0)
        if t < t_in:
            return None
        tr = max(math.floor(t / REPORT_EVERY) * REPORT_EVERY, t_in)
        if s.kind == "quiet":
            tr = min(tr, self.t_at(s.prog("EE")) + 1.0)
        if s.kind == "overdue":
            t_stall, t_go = self.t_at(STALL_AT), self.t_at(STALL_AT) + STALL_FOR
            if t_stall <= t < t_go:
                tr = min(tr, self.t_at(self.spec.prog("BZA")) + DWELL)
        return min(tr, self.t_at(TOTAL))

    def delay(self, t: float) -> float:
        return t - self.progress(t)

    # -- evidence ---------------------------------------------------------------------
    def last_station(self, p: float) -> tuple[int, str]:
        idx = 0
        for i, st in enumerate(self.spec.route):
            if self.spec.prog(st) <= p + 1e-6:
                idx = i
        return idx, self.spec.route[idx]

    def evidence(self, t: float) -> Evidence | None:
        tr = self.last_report(t)
        if tr is None:
            return None
        p = self.progress(tr)
        idx, st = self.last_station(p)
        event = "ARR" if idx == len(self.spec.route) - 1 else "DEP"
        return Evidence(event=event, station=st, seq=idx + 1, at=_ts(self.start, tr),
                        age_min=round(t - tr, 2), delay_min=round(self.delay(tr), 1))

    def tier(self, t: float) -> Tier:
        if self.spec.kind == "cancelled":
            return "EXCEPTION"
        tr = self.last_report(t)
        return tier_for_age(None if tr is None else t - tr)

    def reported(self, station: str, t: float) -> bool:
        tr = self.last_report(t)
        return tr is not None and self.t_at(self.spec.prog(station)) <= tr + 1e-6

    def completed(self, t: float) -> bool:
        return self.reported(self.spec.route[-1], t)

    def status(self, t: float) -> str:
        if self.spec.kind == "cancelled":
            return "cancelled"
        if self.last_report(t) is None:
            return "not_started"
        return "completed" if self.completed(t) else "running"

    # -- forecasts --------------------------------------------------------------------
    def sched_arr(self, station: str) -> datetime:
        return _ts(self.start, self.spec.prog(station))

    def forecast(self, station: str, t: float, now: datetime) -> StopForecast | None:
        """Forecast for `station` as known at sim minute t (None if already reported)."""
        if self.reported(station, t):
            return None
        seq = self.spec.route.index(station) + 1
        tier = self.tier(t)
        tr = self.last_report(t)
        issued_t = tr if tr is not None else min(t, 0.0)
        issued = _ts(self.start, issued_t)
        fc_id = f"{self.run_id}|{seq}|{_ms(issued)}"
        sched = self.sched_arr(station)
        if tier == "EXCEPTION":
            return StopForecast(fc_id=fc_id, issued_at=issued, tier=tier, eta=None, window=None,
                                carry_forward=None, reasons=["Run cancelled"])
        d_last = self.delay(tr) if tr is not None else self.spec.base
        carry = _ts(sched, d_last)
        if tier == "DARK":
            why = ("No report yet; schedule only" if tr is None
                   else f"No report for {t - tr:.0f} min; schedule + last verified event")
            return StopForecast(fc_id=fc_id, issued_at=issued, tier=tier, eta=None, window=None,
                                carry_forward=carry, reasons=[why])
        horizon = max(0.0, (carry - now).total_seconds() / 60.0)
        recovery = min(3.0, 0.1 * horizon) if d_last > 0 else 0.0
        eta = _ts(carry, -recovery)
        half = (3.0 + 0.12 * horizon) * TIER_WIDEN[tier]
        window = Window(lo=_ts(eta, -0.8 * half), hi=_ts(eta, 1.2 * half))
        ev = self.evidence(t)
        reasons = [f"Last report {ev.event} {ev.station} {ev.age_min:.0f} min ago",
                   f"Running {d_last:+.0f} min vs schedule"] if ev else []
        if recovery:
            reasons.append(f"Typical recovery of {recovery:.0f} min on remaining segments")
        fc = StopForecast(fc_id=fc_id, issued_at=issued, tier=tier, eta=eta, window=window,
                          carry_forward=carry, reasons=reasons)
        if eta < now:
            fc = overdue_policy(fc, now)
        return fc

    def next_station(self, t: float) -> str | None:
        for st in self.spec.route:
            if not self.reported(st, t):
                return st
        return None

    def est_progress(self, t: float) -> float:
        tr = self.last_report(t)
        if tr is None:
            return 0.0
        p = self.progress(tr) + (t - tr)
        nxt = self.next_station(t)
        cap = (self.spec.prog(nxt) - 0.5) if nxt else TOTAL
        return max(0.0, min(p, cap, TOTAL))


class FakeEngine:
    """Deterministic `ServeEngine` over the BZA corridor (see module docstring)."""

    name = "fake"

    # -- helpers ----------------------------------------------------------------------
    @staticmethod
    def _run(run_id: str) -> _Run:
        try:
            train_no, ds = run_id.split(":", 1)
            d = date.fromisoformat(ds)
        except ValueError as e:
            raise KeyError(f"unknown run {run_id!r}") from e
        spec = _BY_NO.get(train_no)
        if spec is None or not FIRST_DAY <= d <= LAST_DAY:
            raise KeyError(f"unknown run {run_id!r}")
        return _Run(spec, d)

    @staticmethod
    def _runs_near(at: datetime) -> list[_Run]:
        out = []
        for d in (at.date() - timedelta(days=1), at.date()):
            if FIRST_DAY <= d <= LAST_DAY:
                out.extend(_Run(s, d) for s in SPECS)
        return out

    @staticmethod
    def _stations(stations: list[str] | None) -> list[str]:
        if not stations:
            return list(BZA_CORRIDOR)
        bad = [s for s in stations if s not in OFFSETS]
        if bad:
            raise ValueError(f"stations not on the fake corridor: {bad}")
        return sorted(set(stations), key=BZA_CORRIDOR.index)

    # -- protocol ---------------------------------------------------------------------
    def replay_info(self) -> ReplayInfo:
        return ReplayInfo(first_day=FIRST_DAY, last_day=LAST_DAY, default_start=DEFAULT_START,
                          corridor=self.corridor(list(BZA_CORRIDOR)))

    def corridor(self, stations: list[str]) -> list[CorridorStation]:
        sts = self._stations(stations)
        base = OFFSETS[sts[0]]
        return [CorridorStation(station=s, offset_min=OFFSETS[s] - base, is_junction=s in JUNCTIONS)
                for s in sts]

    def corridor_runs(self, stations: list[str], at: datetime) -> list[RunSummary]:
        at = _utc(at)
        sts = self._stations(stations)
        lo, hi = OFFSETS[sts[0]], OFFSETS[sts[-1]]
        out: list[RunSummary] = []
        for r in self._runs_near(at):
            t = r.t_of(at)
            if t > TOTAL + 120:
                continue
            if r.spec.kind == "cancelled":
                if not 0 <= t <= TOTAL:
                    continue
                st0 = r.spec.route[0]
                pos = OFFSETS[st0]
                summ = RunSummary(run_id=r.run_id, train_no=r.spec.train_no, category=r.spec.category,
                                  direction=r.spec.direction, from_station=st0,
                                  to_station=r.spec.route[1], position=pos - lo, delay_min=None,
                                  tier="EXCEPTION", next_eta=None)
            else:
                if r.status(t) != "running":
                    continue
                ev = r.evidence(t)
                p = r.est_progress(t)
                pos = p if r.spec.direction == "down" else TOTAL - p
                _, frm = r.last_station(r.progress(r.last_report(t)))
                nxt = r.next_station(t)
                fc = r.forecast(nxt, t, at) if nxt else None
                summ = RunSummary(run_id=r.run_id, train_no=r.spec.train_no, category=r.spec.category,
                                  direction=r.spec.direction, from_station=frm, to_station=nxt,
                                  position=round(pos - lo, 2), delay_min=ev.delay_min if ev else None,
                                  tier=r.tier(t), next_eta=fc.eta if fc else None)
            if lo - 1e-6 <= pos <= hi + 1e-6:
                out.append(summ)
        return sorted(out, key=lambda s: (s.position, s.run_id))

    def find_run(self, train_no: str, service_date: date) -> str | None:
        if train_no in _BY_NO and FIRST_DAY <= service_date <= LAST_DAY:
            return f"{train_no}:{service_date.isoformat()}"
        return None

    def run_view(self, run_id: str, at: datetime) -> RunView:
        at = _utc(at)
        r = self._run(run_id)
        t = r.t_of(at)
        status = r.status(t)
        nxt = r.next_station(t)
        stops = []
        for i, st in enumerate(r.spec.route):
            sa = r.sched_arr(st)
            actual_arr = actual_dep = None
            if r.reported(st, t):
                st_status = "passed"
                ta = r.t_at(r.spec.prog(st))
                actual_arr = _ts(r.start, ta)
                if i < len(r.spec.route) - 1 and r.last_report(t) >= ta + DWELL:
                    actual_dep = _ts(r.start, ta + DWELL)
            else:
                st_status = "next" if st == nxt and status == "running" else "upcoming"
            fc = None if st_status == "passed" else r.forecast(st, t, at)
            stops.append(StopView(seq=i + 1, station=st, sched_arr=sa, sched_dep=_ts(sa, DWELL),
                                  actual_arr=actual_arr, actual_dep=actual_dep, status=st_status,
                                  forecast=fc))
        return RunView(run_id=r.run_id, train_no=r.spec.train_no, train_name=r.spec.name,
                       category=r.spec.category, service_date=r.d, as_of=at, status=status,
                       tier=r.tier(t), evidence=r.evidence(t), stops=stops)

    def stop_history(self, run_id: str, seq: int, at: datetime) -> list[StopForecast]:
        at = _utc(at)
        r = self._run(run_id)
        if not 1 <= seq <= len(r.spec.route):
            raise KeyError(f"unknown stop {seq} for {run_id}")
        st = r.spec.route[seq - 1]
        t = r.t_of(at)
        tr_now = r.last_report(t)
        if tr_now is None:
            return []
        out: list[StopForecast] = []
        seen: set[str] = set()
        k = r.t_at(0.0)
        while k <= tr_now + 1e-6:
            tr = r.last_report(k)
            if tr is not None and not r.reported(st, k):
                fc = r.forecast(st, tr, _ts(r.start, tr))
                if fc is not None and fc.fc_id not in seen:
                    seen.add(fc.fc_id)
                    out.append(fc)
            k = math.floor(k / REPORT_EVERY) * REPORT_EVERY + REPORT_EVERY
        return out[-30:]

    def station_board(self, station: str, at: datetime, window_min: int = 120) -> list[BoardRow]:
        at = _utc(at)
        if station not in OFFSETS:
            raise KeyError(f"unknown station {station!r}")
        rows: list[tuple[datetime, BoardRow]] = []
        for r in self._runs_near(at):
            t = r.t_of(at)
            sa = r.sched_arr(station)
            actual = _ts(r.start, r.t_at(r.spec.prog(station))) if r.reported(station, t) else None
            fc = None if actual else r.forecast(station, t, at)
            key = actual or (fc.eta if fc and fc.eta else None) or sa
            if at - timedelta(minutes=30) <= key <= at + timedelta(minutes=window_min):
                rows.append((key, BoardRow(run_id=r.run_id, train_no=r.spec.train_no,
                                           category=r.spec.category, sched_arr=sa,
                                           actual_arr=actual, forecast=fc)))
        return [row for _, row in sorted(rows, key=lambda x: (x[0], x[1].run_id))]

    def explain(self, fc_id: str) -> ExplainView:
        try:
            run_id, seq_s, ms_s = fc_id.split("|")
            seq, ms = int(seq_s), int(ms_s)
        except ValueError as e:
            raise KeyError(f"unknown forecast {fc_id!r}") from e
        r = self._run(run_id)
        if not 1 <= seq <= len(r.spec.route):
            raise KeyError(f"unknown forecast {fc_id!r}")
        st = r.spec.route[seq - 1]
        issued = datetime.fromtimestamp(ms / 1000, tz=UTC)
        t = r.t_of(issued)
        d = r.delay(t)
        ev = r.evidence(t)
        horizon = r.spec.prog(st) - r.progress(t)
        h = int(hashlib.sha1(fc_id.encode()).hexdigest()[:6], 16)
        contribs = [
            Contribution(feature="delay_last", value=round(d, 1), minutes=round(0.85 * d, 2)),
            Contribution(feature="horizon_min", value=round(horizon, 1),
                         minutes=round(-0.04 * horizon, 2)),
            Contribution(feature="evidence_age_min", value=ev.age_min if ev else None,
                         minutes=round(0.05 * (ev.age_min if ev else 0), 2)),
            Contribution(feature="category", value=r.spec.category,
                         minutes=-1.2 if r.spec.category in {"Rajdhani", "Shatabdi"} else 0.6),
            Contribution(feature="hour_of_day", value=issued.hour, minutes=round((h % 40 - 20) / 10, 2)),
            Contribution(feature="segment_hist_recovery", value=st,
                         minutes=round(-((h >> 8) % 30) / 10, 2)),
        ]
        contribs.sort(key=lambda c: -abs(c.minutes))
        changed = [f"New {ev.event} report at {ev.station} (delay {ev.delay_min:+.0f} min)"] if ev else []
        return ExplainView(fc_id=fc_id, run_id=run_id, seq=seq, changed=changed, contributions=contribs)

    def hold(self, stations: list[str], at: datetime, run_id: str, station: str,
             minutes: float) -> list[HoldRow]:
        at = _utc(at)
        r = self._run(run_id)
        if station not in OFFSETS:
            raise ValueError(f"unknown station {station!r}")
        t = r.t_of(at)
        base_dep = _ts(r.sched_arr(station), DWELL + max(0.0, r.delay(max(t, 0.0))))
        rows = [HoldRow(run_id=r.run_id, station=station, event="DEP", eta_base=base_dep,
                        eta=_ts(base_dep, minutes), delta_min=float(minutes),
                        binding_constraint="hold (scenario input)", binding_run_id=None)]
        followers = [s for s in SPECS if s.train_no != r.spec.train_no and s.kind != "cancelled"]
        followers.sort(key=lambda s: (s.direction != r.spec.direction,
                                      (s.entry_min - r.spec.entry_min) % 1440))
        route = r.spec.route
        nxt = route[min(route.index(station) + 1, len(route) - 1)]
        prev_run, prev_eta, delta = r.run_id, rows[0].eta, float(minutes)
        for i, s in enumerate(followers[:2]):
            f = _Run(s, r.d)
            delta = max(0.0, round(delta - 4.0 * (i + 1), 1))
            eta_base = _ts(f.sched_arr(station), max(0.0, f.delay(max(f.t_of(at), 0.0))))
            eta = max(_ts(eta_base, delta), _ts(prev_eta, 4.0))
            rows.append(HoldRow(run_id=f.run_id, station=station, event="ARR", eta_base=eta_base,
                                eta=eta, delta_min=round((eta - eta_base).total_seconds() / 60, 1),
                                binding_constraint=f"headway {station}-{nxt} (4 min)",
                                binding_run_id=prev_run))
            prev_run, prev_eta = f.run_id, eta
        return rows
