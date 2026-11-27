"""LakeEngine: the ServeEngine implementation over the parquet lake (card C15).

    eng = LakeEngine("data/lake")                    # loads the replay window once (~seconds)
    eng.run_view("12704:2026-11-20", datetime(2026, 11, 20, 15, 30, tzinfo=UTC))

Rules (see docs/handoffs/C15.md for the full list):
  * State at `at` uses only reported observations with occurred_at + LAG <= at (tle.serve.state).
  * Tier from evidence age (contract.tier_for_age); cancelled/diverted runs -> EXCEPTION, no ETA.
  * Model range (<= MAX_STOPS_AHEAD stops and <= MAX_HORIZON_MIN scheduled minutes after the
    evidence event): LightGBM ETA + calibrated window, features from the shared builder code.
    Beyond: carry-forward ETA (sched_arr + current delay), no window.
  * DARK (age > 60 min): no ETA. ETAs never decrease along a run (running max).
  * ETA in the past without a reported arrival -> tle.serve.policy.overdue_policy (user's call).
  * Errors: KeyError for unknown run / fc_id / station / seq (API -> 404); ValueError for bad
    inputs such as `at` outside the loaded window or an invalid hold (API -> 422).
"""
from __future__ import annotations

import json
import threading
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import polars as pl

import tle.serve.policy as policy
from tle.network.graph import load_graph
from tle.serve import explain as X
from tle.serve.contract import (
    BZA_CORRIDOR, BoardRow, CorridorStation, Evidence, ExplainView, HoldRow, ReplayInfo, RunSummary,
    RunView, StopForecast, StopView, Window, tier_for_age,
)
from tle.serve.issuer import Issuer
from tle.serve.layout import corridor_layout, position
from tle.serve.ledger import Ledger
from tle.serve.state import LAG_MS, LakeState, epoch_ms, from_ms, to_utc

UTC = timezone.utc
DEFAULT_START = datetime(2026, 11, 20, 15, 0, tzinfo=UTC)
SPAN_MS = 3 * 3600_000             # corridor_runs: schedule must span `at` +- 3 h
APPROACH_MS = 60 * 60_000          # approaching runs shown if projected at the corridor within 60 min
BEYOND = "Beyond model range: current delay carried forward"


def _sec(t: datetime) -> datetime:
    """Round to the whole second (display precision; the model is not more precise)."""
    return (t + timedelta(microseconds=500_000)).replace(microsecond=0)


def fc_id_for(run_id: str, seq: int, issued_at: datetime) -> str:
    return f"{run_id}|{seq}|{epoch_ms(issued_at)}"


def parse_fc_id(fc_id: str) -> tuple[str, int, int]:
    try:
        run_id, seq, ms = fc_id.rsplit("|", 2)
        return run_id, int(seq), int(ms)
    except ValueError as e:
        raise KeyError(f"bad fc_id {fc_id!r}") from e


class _LRU(OrderedDict):
    """Small thread-safe LRU (the API calls the engine from worker threads)."""

    def __init__(self, n: int):
        super().__init__()
        self.n = n
        self._lock = threading.Lock()

    def get(self, k, default=None):
        with self._lock:
            return super().get(k, default)

    def put(self, k, v):
        with self._lock:
            self[k] = v
            self.move_to_end(k)
            while len(self) > self.n:
                self.popitem(last=False)


class LakeEngine:
    def __init__(self, lake="data/lake", source: str = "pjay_live", model_dir=None,
                 days: tuple[date, date] | None = None, *, hist_dir=None, ledger_root=None,
                 margin_days: int = 1, log=print):
        self.lake, self.source = Path(lake), source
        if model_dir is None:   # champion pointer (models/CHAMPION.json), else models/lgbm_q_v2
            from tle.ops.promote import champion_dir

            model_dir = champion_dir()
        model_dir = Path(model_dir)
        card = json.loads((model_dir / "card.json").read_text(encoding="utf-8"))
        if days is None:
            lo, hi = card["split_dates"]["test"]
            days = (date.fromisoformat(lo), date.fromisoformat(hi))
        self.days = (days[0], days[1])
        load_days = (days[0] - timedelta(days=margin_days), days[1])
        self.state = LakeState(self.lake, source, load_days, log=log)
        fv = card.get("features_version", "2")
        self.issuer = Issuer(model_dir, Path(hist_dir) if hist_dir else self.lake / "features" / f"v={fv}" / "_hist")
        self.model_name = self.issuer.model_name
        try:
            self.nodes, self.edges = load_graph(self.lake)
        except Exception:   # no network graph: corridor offsets fall back to the schedule
            self.nodes, self.edges = None, None
        self.ledger = Ledger(ledger_root if ledger_root is not None else self.lake)
        # Valid `at`: from the first loaded origin day (IST midnight) to 3 days after the last day.
        self.at_min = datetime(load_days[0].year, load_days[0].month, load_days[0].day, tzinfo=UTC) - timedelta(hours=6)
        self.at_max = datetime(days[1].year, days[1].month, days[1].day, tzinfo=UTC) + timedelta(days=3)
        self._corridors: dict[tuple, tuple] = {}
        self._corr_cache = _LRU(64)
        self._hold_cache = _LRU(8)          # hold() corridor snapshots (C30)
        self._next_cache = _LRU(20_000)
        self._stops_cache: dict[str, list[dict]] = {}

    # ================================================================ helpers
    def _at(self, at: datetime) -> datetime:
        at = to_utc(at)
        if not (self.at_min <= at <= self.at_max):
            raise ValueError(f"at={at.isoformat()} outside the loaded replay window "
                             f"[{self.at_min.isoformat()}, {self.at_max.isoformat()}]")
        return at

    def _meta(self, run_id: str):
        m = self.state.runs.get(run_id)
        if m is None:
            raise KeyError(f"unknown run_id {run_id!r}")
        return m

    def _stops(self, run_id: str) -> list[dict]:
        s = self._stops_cache.get(run_id)
        if s is None:
            s = self.state.stops(run_id)
            self._stops_cache[run_id] = s
        return s

    def _ev(self, i: int) -> dict:
        v = self.state.ev_value
        return {"seq": v(i, "seq"), "event": v(i, "event"), "station": v(i, "station"),
                "delay": v(i, "d_last"), "at": v(i, "occurred_at"), "sched_issue": v(i, "sched_issue")}

    def _log(self, run_id: str, seq: int, station: str, fc: StopForecast) -> None:
        self.ledger.log(run_id, self.state.runs[run_id].service_date, seq, station, fc)

    def _status(self, meta, ev_i, known) -> str:
        if meta.exception in ("cancelled", "diverted"):
            return meta.exception
        if ev_i is None and not known:
            return "not_started"
        if "ARR" in known.get(meta.last_seq, {}) or (ev_i is not None and self.state.ev_value(ev_i, "seq") >= meta.last_seq):
            return "completed"
        return "running"

    def _exception_fc(self, meta, seq: int, at: datetime) -> StopForecast:
        return StopForecast(fc_id=fc_id_for(meta.run_id, seq, at), issued_at=at, tier="EXCEPTION", eta=None,
                            window=None, carry_forward=None, model=self.model_name,
                            reasons=[f"Run {meta.exception}"])

    # ================================================================ forecasting core
    def _forecasts(self, picks: list[tuple[str, int, datetime, int | None]]) -> list[dict[int, StopForecast]]:
        """For each pick (run_id, evidence row, issue_at, max_seq) -> {seq: StopForecast} for the
        run's later stops (seq > evidence seq, sched_arr known, seq <= max_seq)."""
        if not picks:
            return []
        live = [i for i, p in enumerate(picks)
                if tier_for_age((epoch_ms(p[2]) - epoch_ms(self.state.ev_value(p[1], "occurred_at"))) / 60000) != "DARK"]
        model_rows: dict[int, dict[int, tuple]] = {}
        if live:
            ex = self.issuer.issue(self.state, [picks[i] for i in live])
            if ex.height:
                for pk, ts, q10, q50, q90, hd, hn in ex.select(
                        "_pick", "target_seq", "q10", "q50", "q90", "hist_delta_med", "hist_n").iter_rows():
                    model_rows.setdefault(live[pk], {})[ts] = (q10, q50, q90, hd, hn)
        out = []
        for k, (run_id, ev_i, issue_at, max_seq) in enumerate(picks):
            issue_at = to_utc(issue_at)
            ev = self._ev(ev_i)
            age = (issue_at - ev["at"]).total_seconds() / 60.0
            tier = tier_for_age(age)
            d = float(ev["delay"])
            known = self.state.known_times(run_id, epoch_ms(issue_at))
            base = [X.evidence_reason(ev["event"], ev["station"], d, ev["at"])]
            if tier in ("AGING", "STALE"):
                base.append(X.age_reason(age))
            rows = model_rows.get(k, {})
            res: dict[int, StopForecast] = {}
            run_max = None
            for st in self._stops(run_id):
                seq = st["seq"]
                if seq <= ev["seq"] or st["sched_arr"] is None or (max_seq is not None and seq > max_seq):
                    continue
                sa = st["sched_arr"]
                cf = sa + timedelta(minutes=d)
                fid = fc_id_for(run_id, seq, issue_at)
                if tier == "DARK":
                    res[seq] = StopForecast(fc_id=fid, issued_at=issue_at, tier="DARK", eta=None, window=None,
                                            carry_forward=cf, model=self.model_name,
                                            reasons=base + [f"{X.age_reason(age)}: too old for an ETA"])
                    continue
                window, reasons = None, list(base)
                if seq in rows:
                    q10, q50, q90, hd, hn = rows[seq]
                    eta = _sec(sa + timedelta(minutes=d + q50))
                    lo, hi = _sec(sa + timedelta(minutes=d + q10)), _sec(sa + timedelta(minutes=d + q90))
                    hr = X.hist_reason(hd, hn, st["station"])
                    if hr:
                        reasons.append(hr)
                else:
                    eta, lo, hi = cf, None, None
                    reasons.append(BEYOND)
                if run_max is not None and eta < run_max:
                    eta = run_max
                run_max = eta
                if lo is not None:
                    window = Window(lo=min(lo, eta), hi=max(hi, eta))
                fc = StopForecast(fc_id=fid, issued_at=issue_at, tier=tier, eta=eta, window=window,
                                  carry_forward=cf, model=self.model_name, reasons=reasons)
                if eta < issue_at and "ARR" not in known.get(seq, {}):
                    fc = policy.overdue_policy(fc, issue_at)
                res[seq] = fc
            out.append(res)
        return out

    # ================================================================ ServeEngine
    def replay_info(self) -> ReplayInfo:
        lo = datetime(self.days[0].year, self.days[0].month, self.days[0].day, tzinfo=UTC)
        hi = datetime(self.days[1].year, self.days[1].month, self.days[1].day, 23, 59, tzinfo=UTC)
        start = DEFAULT_START if lo <= DEFAULT_START <= hi else lo + timedelta(hours=12)
        return ReplayInfo(first_day=self.days[0], last_day=self.days[1], default_start=start,
                          corridor=self.corridor(BZA_CORRIDOR))

    def corridor(self, stations: list[str]) -> list[CorridorStation]:
        return list(self._corridor(stations)[0])

    def _corridor(self, stations: list[str]):
        key = tuple(stations)
        if key in self._corridors:
            return self._corridors[key]
        if not stations:
            raise ValueError("empty corridor")
        layout = corridor_layout(list(stations), self.nodes, self.edges, self.state.sched)
        cidx = {s: i for i, s in enumerate(stations)}
        parts = [self.state.by_station[s] for s in stations if s in self.state.by_station]
        runs: dict[str, list] = {}
        if parts:
            df = pl.concat(parts).sort("run_id", "seq")
            for rid, seq, stn, sa, sd in df.select(
                    "run_id", "seq", "station", pl.col("sched_arr").dt.epoch("ms"),
                    pl.col("sched_dep").dt.epoch("ms")).iter_rows():
                runs.setdefault(rid, []).append((seq, stn, cidx[stn], sa, sd))
        span = {}
        for rid, cs in runs.items():
            ts = [t for c in cs for t in (c[3], c[4]) if t is not None]
            if ts:
                span[rid] = (min(ts), max(ts))
        self._corridors[key] = (layout, runs, span)
        return self._corridors[key]

    def find_run(self, train_no: str, service_date: date) -> str | None:
        t = str(train_no).strip()
        for cand in (t, t.zfill(5), t.lstrip("0")):
            r = self.state.by_train.get((cand, service_date))
            if r is not None:
                return r
        return None

    def run_view(self, run_id: str, at: datetime) -> RunView:
        meta = self._meta(run_id)
        at = self._at(at)
        at_ms = epoch_ms(at)
        known = self.state.known_times(run_id, at_ms)
        ev_i = self.state.evidence_index(run_id, at_ms)
        status = self._status(meta, ev_i, known)
        evidence, tier, ev = None, "DARK", None
        if ev_i is not None:
            ev = self._ev(ev_i)
            age = (at - ev["at"]).total_seconds() / 60.0
            evidence = Evidence(event=ev["event"], station=ev["station"], seq=ev["seq"], at=ev["at"],
                                age_min=round(age, 2), delay_min=float(ev["delay"]), source=self.source)
            tier = tier_for_age(age)
        if status in ("cancelled", "diverted"):
            tier = "EXCEPTION"
        fcs: dict[int, StopForecast] = {}
        if status == "running" and ev_i is not None:
            fcs = self._forecasts([(run_id, ev_i, at, None)])[0]
        ev_seq = ev["seq"] if ev else 0
        if status == "completed":
            ev_seq = meta.last_seq
        stops, next_set = [], False
        for st in self._stops(run_id):
            seq = st["seq"]
            k = known.get(seq, {})
            passed = seq <= ev_seq or "ARR" in k or "DEP" in k
            if passed:
                s = "passed"
            elif not next_set:
                s, next_set = "next", True
            else:
                s = "upcoming"
            fc = None
            if not passed:
                if status in ("cancelled", "diverted"):
                    fc = self._exception_fc(meta, seq, at)
                else:
                    fc = fcs.get(seq)
                if fc is not None:
                    self._log(run_id, seq, st["station"], fc)
            stops.append(StopView(seq=seq, station=st["station"], sched_arr=st["sched_arr"],
                                  sched_dep=st["sched_dep"], actual_arr=k.get("ARR"), actual_dep=k.get("DEP"),
                                  status=s, forecast=fc))
        return RunView(run_id=run_id, train_no=meta.train_no, train_name=meta.train_name, category=meta.category,
                       service_date=meta.service_date, as_of=at, status=status, tier=tier, evidence=evidence,
                       stops=stops)

    def stop_history(self, run_id: str, seq: int, at: datetime) -> list[StopForecast]:
        meta = self._meta(run_id)
        at = self._at(at)
        stop = next((s for s in self._stops(run_id) if s["seq"] == seq), None)
        if stop is None:
            raise KeyError(f"run {run_id!r} has no stop seq={seq}")
        if meta.exception in ("cancelled", "diverted") or stop["sched_arr"] is None:
            return []
        at_ms = epoch_ms(at)
        rows = self.state.evidence_rows(run_id, at_ms)
        avail = self.state.ev_avail
        picks, seen = [], set()
        for j, i in enumerate(rows):
            if j + 1 < len(rows) and avail[rows[j + 1]] == avail[i]:
                continue          # same availability instant: the later row is the evidence then
            if self.state.ev_value(i, "seq") >= seq:
                break             # evidence reached the stop: no more forecasts for it
            t = from_ms(int(avail[i]))
            known = self.state.known_times(run_id, int(avail[i]))
            if "ARR" in known.get(seq, {}):
                break
            picks.append((run_id, i, t, seq))
            seen.add(int(avail[i]))
        if rows and at_ms not in seen:
            i = rows[-1]
            if self.state.ev_value(i, "seq") < seq and "ARR" not in self.state.known_times(run_id, at_ms).get(seq, {}):
                picks.append((run_id, i, at, seq))
        picks = picks[-300:]
        out = []
        for res in self._forecasts(picks):
            fc = res.get(seq)
            if fc is not None:
                self._log(run_id, seq, stop["station"], fc)
                out.append(fc)
        return out

    def station_board(self, station: str, at: datetime, window_min: int = 120) -> list[BoardRow]:
        g = self.state.by_station.get(station)
        if g is None:
            raise KeyError(f"unknown station {station!r}")
        at = self._at(at)
        at_ms = epoch_ms(at)
        lo, hi = at_ms - 30 * 60_000, at_ms + int(window_min) * 60_000
        rows = g.filter(pl.col("sched_arr").is_not_null()
                        & pl.col("sched_arr").dt.epoch("ms").is_between(lo, hi)).sort("sched_arr")
        entries, picks = [], []
        for rid, seq, sa in rows.select("run_id", "seq", "sched_arr").iter_rows():
            meta = self.state.runs[rid]
            known = self.state.known_times(rid, at_ms)
            ev_i = self.state.evidence_index(rid, at_ms)
            status = self._status(meta, ev_i, known)
            act = known.get(seq, {}).get("ARR")
            pick = None
            if (status == "running" and ev_i is not None and act is None
                    and self.state.ev_value(ev_i, "seq") < seq):
                pick = len(picks)
                picks.append((rid, ev_i, at, seq))
            entries.append((rid, seq, sa, meta, act, status, pick))
        res = self._forecasts(picks)
        out = []
        for rid, seq, sa, meta, act, status, pick in entries:
            fc = None
            if status in ("cancelled", "diverted"):
                fc = self._exception_fc(meta, seq, at)
            elif pick is not None:
                fc = res[pick].get(seq)
            if fc is not None:
                self._log(rid, seq, station, fc)
            out.append(BoardRow(run_id=rid, train_no=meta.train_no, category=meta.category, sched_arr=sa,
                                actual_arr=act, forecast=fc))
        return out

    def corridor_runs(self, stations: list[str], at: datetime) -> list[RunSummary]:
        at = self._at(at)
        at_ms = epoch_ms(at)
        ckey = (tuple(stations), at_ms)
        hit = self._corr_cache.get(ckey)
        if hit is not None:
            return list(hit)
        layout, runs, span = self._corridor(stations)
        off = [c.offset_min for c in layout]
        items, need = [], []
        for rid, (t0, t1) in span.items():
            if not (t0 - SPAN_MS <= at_ms <= t1 + SPAN_MS):
                continue
            meta = self.state.runs[rid]
            if meta.exception in ("cancelled", "diverted"):
                continue
            ev_i = self.state.evidence_index(rid, at_ms)
            if ev_i is None:
                continue
            known = self.state.known_times(rid, at_ms)
            if self._status(meta, ev_i, known) != "running":
                continue
            ev = self._ev(ev_i)
            cs = runs[rid]
            prev = next((c for c in reversed(cs) if c[0] <= ev["seq"]), None)
            nxt = next((c for c in cs if c[0] > ev["seq"]), None)
            occ_ms = epoch_ms(ev["at"])
            d = float(ev["delay"])
            if prev is None:   # approaching the corridor
                t_n = nxt[3] if nxt[3] is not None else nxt[4]
                if t_n is None or t_n + d * 60_000 > at_ms + APPROACH_MS:
                    continue
                pos = off[nxt[2]]
            elif nxt is None:  # past the last corridor stop: only while standing at it
                if not (ev["seq"] == prev[0] and ev["event"] == "ARR"):
                    continue
                pos = off[prev[2]]
            else:
                moving = ev["event"] == "DEP"
                t_eq = epoch_ms(ev["sched_issue"]) + ((at_ms - occ_ms) if moving else 0)
                p_dep = prev[4] if prev[4] is not None else prev[3]
                pos = position(off[prev[2]], off[nxt[2]], p_dep, nxt[3], t_eq, moving)
            if prev is not None and nxt is not None:
                direction = "down" if nxt[2] > prev[2] else "up"
            elif len(cs) >= 2:
                direction = "down" if cs[1][2] > cs[0][2] else "up"
            else:
                direction = "down"
            age = (at_ms - occ_ms) / 60000.0
            tier = tier_for_age(age)
            it = {"rid": rid, "meta": meta, "dir": direction, "pos": pos, "delay": d, "tier": tier,
                  "from": prev[1] if prev else ev["station"], "to": nxt[1] if nxt else None, "eta": None}
            if nxt is not None and tier != "DARK" and nxt[3] is not None:
                k = (rid, ev_i, at_ms // 60_000, nxt[0])
                fc = self._next_cache.get(k)
                if fc is None:
                    need.append((it, k, (rid, ev_i, at, nxt[0]), nxt))
                else:
                    it["eta"] = fc.eta
            items.append(it)
        if need:
            res = self._forecasts([n[2] for n in need])
            for (it, k, _, nxt), r in zip(need, res):
                fc = r.get(nxt[0])
                if fc is not None:
                    self._next_cache.put(k, fc)
                    self._log(it["rid"], nxt[0], nxt[1], fc)
                    it["eta"] = fc.eta
        out = [RunSummary(run_id=i["rid"], train_no=i["meta"].train_no, category=i["meta"].category,
                          direction=i["dir"], from_station=i["from"], to_station=i["to"],
                          position=round(i["pos"], 2), position_inferred=True, delay_min=i["delay"],
                          tier=i["tier"], next_eta=i["eta"])
               for i in sorted(items, key=lambda i: (i["pos"], i["rid"]))]
        self._corr_cache.put(ckey, out)
        return list(out)

    def explain(self, fc_id: str) -> ExplainView:
        run_id, seq, ms = parse_fc_id(fc_id)
        meta = self._meta(run_id)
        if not any(s["seq"] == seq for s in self._stops(run_id)):
            raise KeyError(f"run {run_id!r} has no stop seq={seq}")
        issued = from_ms(ms)
        ev_i = self.state.evidence_index(run_id, ms)
        if ev_i is None:
            raise KeyError(f"no evidence for {run_id!r} at {issued.isoformat()}")
        ev = self._ev(ev_i)
        age = (issued - ev["at"]).total_seconds() / 60.0
        tier = "EXCEPTION" if meta.exception in ("cancelled", "diverted") else tier_for_age(age)
        prev = self._ev(ev_i - 1) if ev_i > self.state.ev_run_start(run_id) else None
        changed = X.changed_list(ev, prev, age, tier)
        contributions = []
        if tier not in ("DARK", "EXCEPTION") and seq > ev["seq"]:
            ex = self.issuer.features(self.state, [(run_id, ev_i, issued, seq)])
            if ex.height:
                ex = ex.filter(pl.col("target_seq") == seq)
            if ex.height:
                C, names = self.issuer.contributions(ex)
                values = ex.row(0, named=True)
                contributions = X.top_contributions(C[0], names, values)
            else:
                changed.append(BEYOND)
        return ExplainView(fc_id=fc_id, run_id=run_id, seq=seq, changed=changed, contributions=contributions)

    def hold(self, stations: list[str], at: datetime, run_id: str, station: str, minutes: float) -> list[HoldRow]:
        from tle.network.propagate import hold_scenario

        self._meta(run_id)
        at = self._at(at)
        if station not in stations:
            raise ValueError(f"hold station {station!r} is not on the corridor")
        if not (0 < float(minutes) <= 240):
            raise ValueError("minutes must be in (0, 240]")
        snap = self._hold_snapshot(list(stations), at)
        graph = (self.nodes, self.edges) if self.edges is not None else pl.DataFrame()
        df = hold_scenario(snap, graph, run_id, station, float(minutes))   # ValueError if not holdable
        df = df.filter((pl.col("delta_min").abs() > 0.5)
                       | ((pl.col("run_id") == run_id) & (pl.col("station") == station) & (pl.col("event") == "DEP")))
        df = df.sort("eta_base", "run_id", "seq", "event")
        return [HoldRow(run_id=r["run_id"], station=r["station"], event=r["event"], eta_base=r["eta_base"],
                        eta=r["eta"], delta_min=float(r["delta_min"]), binding_constraint=r["binding_constraint"] or "",
                        binding_run_id=r["binding_run_id"], hypothetical=True)
                for r in df.iter_rows(named=True)]

    def _hold_snapshot(self, stations: list[str], at: datetime):
        """Corridor snapshot for `hold`, cached per (stations, at floored to the minute) in a
        small LRU (C30): re-reading the lake took ~100 ms+ per call. The snapshot is taken AT
        the floored minute, so cached and fresh results are identical and never look ahead.
        Snapshots are immutable polars frames; hold_scenario does not modify them."""
        from tle.network.propagate import snapshot_from_lake

        t = at.replace(second=0, microsecond=0)
        key = (tuple(stations), t)
        snap = self._hold_cache.get(key)
        if snap is None:
            snap = snapshot_from_lake(self.lake, self.source, t, stations, lag_min=LAG_MS / 60000)
            self._hold_cache.put(key, snap)
        return snap

    # ================================================================ extras (not in the protocol)
    def features_at(self, run_id: str, at: datetime) -> pl.DataFrame:
        """Model feature rows the engine would use for `run_id` at `at` (parity checks)."""
        self._meta(run_id)
        at = to_utc(at)
        ev_i = self.state.evidence_index(run_id, epoch_ms(at))
        if ev_i is None:
            return pl.DataFrame()
        return self.issuer.features(self.state, [(run_id, ev_i, at, None)])

    def flush_ledger(self):
        return self.ledger.flush()


