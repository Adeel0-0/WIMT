"""Transparent event-graph delay propagation for one corridor snapshot (design §9.5).

    T_j = max(B_j, max_i(T_i + m_ij))

Events are the arrival / departure of each active run at each remaining stop.

B_j (own state):   max(scheduled time [departures always; arrivals if floor_arrivals],
                       snapshot time `at` [an unobserved event cannot be in the past])
Own-run edges:     ARR(k+1) >= DEP(k) + min run time      (binding "own_run")
                   DEP(k)   >= ARR(k)  + min dwell        (binding "own_dwell")
Headway edges:     on each directed edge (a -> b), runs are put in first-come-first-served
                   order by readiness (the time the run could depart ignoring that edge's
                   queue); DEP_k(a) >= DEP_{k-1}(a) + headway (binding "headway",
                   binding_run_id = the leader). The order starts from own-state-only times
                   and is re-derived from the solution until stable (<= 5 rounds); within a
                   round it is fixed, so the constraint graph is a DAG and the monotone
                   fixed-point iteration terminates (capped at max_iter sweeps).

Minimum run time = edge act_run_min_p10, else 0.9 x this run's scheduled run time.
Minimum dwell    = 1 min, or the scheduled dwell if smaller.
Headway          = edge min_headway_min_p05 clipped to [2, 10] min (default 5 if unknown).

Scope / honesty rules:
  * Only these dependencies are modelled. Headway edges are *inferred* from observed
    departure gaps on the same directed stop pair; they are not a confirmed single-line
    section and not a dispatch decision. Overtaking is only "modelled" as re-ordering by
    readiness at a stop; real precedence decisions are not known.
  * `hold_scenario` output is hypothetical by construction and always carries
    hypothetical=True.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import polars as pl

from tle.core.schema import UTC_TS
from tle.lake import scan

BINDINGS = ("schedule", "now", "own_run", "own_dwell", "headway", "hold")
HEADWAY_CLIP = (2.0, 10.0)
HEADWAY_DEFAULT = 5.0
DWELL_DEFAULT = 1.0
RUN_FALLBACK = 0.9
_EPS = 1e-9

STOP_COLS = ["run_id", "train_no", "seq", "station", "sched_arr", "sched_dep"]
POS_COLS = ["run_id", "last_seq", "last_station", "last_event", "last_time", "last_delay_min"]


@dataclass
class Snapshot:
    """Corridor state at instant `at` (UTC).

    stops:    remaining scheduled stops per active run (STOP_COLS). The stop at
              position.last_seq is included only when its departure is still pending.
    position: one row per run (POS_COLS): last reported event, its time and delay.
    """
    at: datetime
    stops: pl.DataFrame
    position: pl.DataFrame
    stations: list[str] = field(default_factory=list)

    @property
    def n_runs(self) -> int:
        return self.position.height


@dataclass
class _Ev:
    key: tuple            # (run_id, seq, event)
    run_id: str
    seq: int
    station: str
    event: str
    sched: float | None   # minutes rel. to `at`
    pred: tuple | None    # previous own event key, None => anchored at position time
    anchor: float | None  # position time (minutes) when pred is None
    own_m: float          # minimum own gap
    own_kind: str         # own_run | own_dwell
    edge: tuple | None    # (station, next_station) for DEP events


def _mins(t: datetime | None, ref: datetime) -> float | None:
    if t is None:
        return None
    return (t - ref).total_seconds() / 60.0


def _edge_stats(graph) -> dict[tuple, tuple]:
    edges = graph[1] if isinstance(graph, tuple) else graph
    if edges is None or edges.height == 0:
        return {}
    cols = edges.columns
    p10 = edges["act_run_min_p10"].to_list() if "act_run_min_p10" in cols else [None] * edges.height
    hw = edges["min_headway_min_p05"].to_list() if "min_headway_min_p05" in cols else [None] * edges.height
    return {
        (f, t): (a, h)
        for f, t, a, h in zip(edges["from_station"].to_list(), edges["to_station"].to_list(), p10, hw)
    }


def _min_run(stats, a, b, sched_run):
    p10 = stats.get((a, b), (None, None))[0]
    if p10 is not None and p10 == p10 and p10 > 0:
        return float(p10)
    if sched_run is not None and sched_run > 0:
        return RUN_FALLBACK * sched_run
    return 0.0


def _headway(stats, a, b):
    h = stats.get((a, b), (None, None))[1]
    if h is None or h != h:
        return HEADWAY_DEFAULT
    return float(min(max(h, HEADWAY_CLIP[0]), HEADWAY_CLIP[1]))


def _build_events(snapshot: Snapshot, stats) -> tuple[list[_Ev], dict]:
    at = snapshot.at
    pos = {r["run_id"]: r for r in snapshot.position.iter_rows(named=True)}
    evs: list[_Ev] = []
    anchors_dep: dict[tuple, list] = {}  # edge -> [(time, run_id)] runs already on the edge
    stops = snapshot.stops.sort("run_id", "seq")
    for (run_id,), g in stops.group_by("run_id", maintain_order=True):
        p = pos.get(run_id)
        if p is None:
            continue
        rows = g.to_dicts()
        last_seq, last_ev = p["last_seq"], p["last_event"]
        t0 = _mins(p["last_time"], at)
        # Optional position column last_sched_dep gives the anchor stop's scheduled
        # departure (for the 0.9 x scheduled-run fallback on the first edge).
        prev_key, prev_station = None, p["last_station"]
        prev_sched_dep = _mins(p.get("last_sched_dep"), at)
        run_evs: list[_Ev] = []
        for i, r in enumerate(rows):
            sa, sd = _mins(r["sched_arr"], at), _mins(r["sched_dep"], at)
            nxt = rows[i + 1]["station"] if i + 1 < len(rows) else None
            pending_dep_only = r["seq"] == last_seq and last_ev == "ARR"
            if r["seq"] < last_seq or (r["seq"] == last_seq and not pending_dep_only):
                continue
            if not pending_dep_only:
                sched_run = (sa - prev_sched_dep) if (sa is not None and prev_sched_dep is not None) else None
                m = _min_run(stats, prev_station, r["station"], sched_run)
                ev = _Ev((run_id, r["seq"], "ARR"), run_id, r["seq"], r["station"], "ARR", sa,
                         prev_key, t0 if prev_key is None else None, m, "own_run", None)
                run_evs.append(ev)
                prev_key = ev.key
            if sd is not None:
                dwell = (sd - sa) if sa is not None else None
                m = DWELL_DEFAULT if dwell is None or dwell < 0 else min(DWELL_DEFAULT, dwell)
                ev = _Ev((run_id, r["seq"], "DEP"), run_id, r["seq"], r["station"], "DEP", sd,
                         prev_key, t0 if prev_key is None else None, m, "own_dwell",
                         (r["station"], nxt) if nxt is not None else None)
                run_evs.append(ev)
                prev_key = ev.key
            prev_station, prev_sched_dep = r["station"], sd
        if last_ev == "DEP" and rows and t0 is not None:
            first = next((r for r in rows if r["seq"] > last_seq), None)
            if first is not None:
                anchors_dep.setdefault((p["last_station"], first["station"]), []).append((t0, run_id))
        evs.extend(run_evs)
    return evs, anchors_dep


def _solve(evs: list[_Ev], anchors_dep, stats, *, floor_arrivals: bool, order=None,
           extra_floor: dict | None = None, max_iter: int = 100,
           max_rounds: int = 5):
    """Fixed-point iteration. Returns (T, binding, binding_run, order, n_iter, converged)."""
    extra_floor = extra_floor or {}
    by_key = {e.key: e for e in evs}

    def base_terms(e: _Ev):
        terms = [("now", 0.0, None)]
        if e.sched is not None and (e.event == "DEP" or floor_arrivals):
            terms.append(("schedule", e.sched, None))
        return terms

    def own_val(e: _Ev, T):
        if e.pred is None:
            return None if e.anchor is None else e.anchor + e.own_m
        return T[e.pred] + e.own_m

    # Own-state-only pass (no headway): first FIFO guess and sweep order.
    T0: dict = {}
    for e in evs:  # evs are in run/seq order, so own predecessors come first
        v = max(t for _, t, _ in base_terms(e))
        o = own_val(e, T0)
        T0[e.key] = v if o is None else max(v, o)
    seq_order = sorted(evs, key=lambda e: (T0[e.key], e.run_id, e.seq, e.event))
    queued: dict = {}
    for e in evs:
        if e.event == "DEP" and e.edge is not None:
            queued.setdefault(e.edge, []).append(e)

    def make_order(ready):
        return {
            edge: [x.key for x in sorted(lst, key=lambda x: (
                ready[x.key], x.sched if x.sched is not None else 0.0, x.run_id))]
            for edge, lst in queued.items()
        }

    def solve_fixed(order):
        leader: dict = {}
        for edge, keys in order.items():
            anc = sorted(anchors_dep.get(edge, []))
            h = _headway(stats, *edge)
            if anc:  # most recent run already on the edge leads the first queued run
                t_anchor, r_anchor = anc[-1]
                leader[keys[0]] = (None, t_anchor + h, r_anchor)
            for a, b in zip(keys, keys[1:]):
                leader[b] = (a, h, by_key[a].run_id)
        T = dict(T0)
        bind: dict = {}
        brun: dict = {}
        ready: dict = {}
        n_iter, converged = 0, False
        while n_iter < max_iter:
            n_iter += 1
            changed = False
            for e in seq_order:
                terms = base_terms(e)
                o = own_val(e, T)
                if o is not None:
                    terms.append((e.own_kind, o, e.run_id))
                ready[e.key] = max(t for _, t, _ in terms)  # own state + upstream, no queue
                if e.key in leader:
                    lk, h, lr = leader[e.key]
                    terms.append(("headway", (T[lk] + h) if lk is not None else h, lr))
                if e.key in extra_floor:
                    terms.append(("hold", extra_floor[e.key], e.run_id))
                vmax = max(t for _, t, _ in terms)
                kind, _, r = next(x for x in terms if x[1] >= vmax - _EPS)
                if vmax > T[e.key] + 1e-6:
                    changed = True
                T[e.key] = max(vmax, T[e.key])
                bind[e.key] = kind
                brun[e.key] = r
            if not changed:
                converged = True
                break
        return T, bind, brun, ready, n_iter, converged

    if order is not None:
        T, bind, brun, _, n_iter, converged = solve_fixed(order)
        return T, bind, brun, order, n_iter, converged
    # First-come-first-served: order each edge by readiness (time the run could depart
    # ignoring that edge's queue), re-derived from the solution until the order is stable.
    order = make_order(T0)
    total = 0
    for _ in range(max_rounds):
        T, bind, brun, ready, n_iter, converged = solve_fixed(order)
        total += n_iter
        new = make_order(ready)
        if new == order:
            break
        order = new
    return T, bind, brun, order, total, converged


def _frame(evs, T, bind, brun, at: datetime) -> pl.DataFrame:
    def ts(m):
        return None if m is None else at + timedelta(minutes=m)
    return pl.DataFrame(
        {
            "run_id": [e.run_id for e in evs],
            "seq": [e.seq for e in evs],
            "station": [e.station for e in evs],
            "event": [e.event for e in evs],
            "sched_time": [ts(e.sched) for e in evs],
            "eta": [ts(T[e.key]) for e in evs],
            "binding_constraint": [bind.get(e.key) for e in evs],
            "binding_run_id": [brun.get(e.key) for e in evs],
        },
        schema={"run_id": pl.Utf8, "seq": pl.Int16, "station": pl.Utf8, "event": pl.Utf8,
                "sched_time": UTC_TS, "eta": UTC_TS, "binding_constraint": pl.Utf8,
                "binding_run_id": pl.Utf8},
    )


def _prepare(snapshot: Snapshot, graph, floor_arrivals):
    stats = _edge_stats(graph)
    evs, anchors = _build_events(snapshot, stats)
    return stats, evs, anchors


def propagate(snapshot: Snapshot, graph, *, floor_arrivals: bool = True, max_iter: int = 100,
              return_info: bool = False):
    """ETA per remaining event of every run in `snapshot`.

    `graph` is the edges frame or a (nodes, edges) tuple from `build_segment_graph`.
    Columns: run_id, seq, station, event, sched_time, eta, binding_constraint, binding_run_id.
    With return_info=True also returns {"n_events", "n_iter", "converged"}.
    """
    stats, evs, anchors = _prepare(snapshot, graph, floor_arrivals)
    T, bind, brun, _, n_iter, conv = _solve(evs, anchors, stats, floor_arrivals=floor_arrivals,
                                            max_iter=max_iter)
    df = _frame(evs, T, bind, brun, snapshot.at)
    if return_info:
        return df, {"n_events": len(evs), "n_iter": n_iter, "converged": conv}
    return df


def hold_scenario(snapshot: Snapshot, graph, run_id: str, station: str, minutes: float, *,
                  floor_arrivals: bool = True, max_iter: int = 100) -> pl.DataFrame:
    """HYPOTHETICAL: delay `run_id`'s departure from `station` by `minutes` vs baseline.

    The queue order on every edge is kept from the baseline (the held train keeps its slot,
    nobody is re-ordered past it), so knock-on deltas are an "if the order is kept" estimate,
    typically an upper bound on what a dispatcher would allow.
    Returns every event with eta_base, eta (scenario), delta_min, the scenario's binding
    constraint, and hypothetical=True. Not a dispatch decision or recommendation.
    """
    stats, evs, anchors = _prepare(snapshot, graph, floor_arrivals)
    Tb, _, _, order, _, _ = _solve(evs, anchors, stats, floor_arrivals=floor_arrivals, max_iter=max_iter)
    held = [e for e in evs if e.run_id == run_id and e.station == station and e.event == "DEP"]
    if not held:
        raise ValueError(f"run {run_id!r} has no pending departure from {station!r} in the snapshot")
    floor = {held[0].key: Tb[held[0].key] + float(minutes)}
    Th, bind, brun, _, n_iter, conv = _solve(evs, anchors, stats, floor_arrivals=floor_arrivals,
                                             order=order, extra_floor=floor, max_iter=max_iter)
    base = _frame(evs, Tb, {}, {}, snapshot.at).select("run_id", "seq", "event", pl.col("eta").alias("eta_base"))
    df = _frame(evs, Th, bind, brun, snapshot.at).join(base, on=["run_id", "seq", "event"], how="left")
    return df.with_columns(
        ((pl.col("eta") - pl.col("eta_base")).dt.total_milliseconds() / 60_000.0).round(3).alias("delta_min"),
        pl.lit(True).alias("hypothetical"),
        pl.lit(f"hold {run_id} DEP {station} +{minutes:g} min").alias("scenario"),
    ).select("run_id", "seq", "station", "event", "sched_time", "eta_base", "eta", "delta_min",
             "binding_constraint", "binding_run_id", "hypothetical", "scenario")


def snapshot_from_lake(lake, source: str, at: datetime, stations: list[str], *,
                       horizon_h: float = 3.0, max_age_h: float = 6.0,
                       lag_min: float = 2.0) -> Snapshot:
    """Active runs on `stations` at `at`, from reported observations only.

    An observation is usable iff occurred_at + lag_min <= at. A run is active when it has a
    usable observation no older than max_age_h, still has stops to make, and one of its
    remaining stops is on the corridor with projected time (sched + last delay) <= at +
    horizon_h. Remaining stops are kept from the current position up to the last such
    corridor stop (stops in between that are off the corridor are kept: they carry own-run
    timing). Runs with a cancelled/diverted exception known by `at` are dropped. Runs that
    have not reported yet (not started) are not included.
    """
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    root = Path(lake)
    src = [source]
    d = at.date()
    dates = (d - timedelta(days=3), d + timedelta(days=1))
    st = list(stations)
    sched_lf = scan(root, "schedule_rev", dates=dates, sources=src)
    runs = sched_lf.filter(pl.col("station").is_in(st)).select("run_id").unique()
    sched = (
        sched_lf.join(runs, on="run_id", how="semi")
        .select(STOP_COLS).sort("run_id", "seq").collect()
    )
    cutoff = at - timedelta(minutes=lag_min)
    obs = (
        scan(root, "observation", dates=dates, sources=src)
        .join(runs, on="run_id", how="semi")
        .filter(pl.col("reported") & pl.col("event").is_in(["ARR", "DEP"])
                & (pl.col("occurred_at") <= pl.lit(cutoff, dtype=UTC_TS)))
        .select("run_id", "seq", "station", "event", "occurred_at", "delay_min")
        .collect()
    )
    exc = (
        scan(root, "exception", dates=dates, sources=src)
        .filter(pl.col("kind").is_in(["cancelled", "diverted"])
                & pl.col("available_at").is_not_null()
                & (pl.col("available_at") <= pl.lit(at, dtype=UTC_TS)))
        .select("run_id").unique().collect()
    )
    pos = (
        obs.with_columns(pl.when(pl.col("event") == "ARR").then(0).otherwise(1).alias("_er"))
        .sort("run_id", "occurred_at", "seq", "_er")
        .group_by("run_id", maintain_order=True).last()
        .filter(pl.col("occurred_at") >= pl.lit(at - timedelta(hours=max_age_h), dtype=UTC_TS))
        .join(exc, on="run_id", how="anti")
        .select(
            "run_id", pl.col("seq").alias("last_seq"), pl.col("station").alias("last_station"),
            pl.col("event").alias("last_event"), pl.col("occurred_at").alias("last_time"),
            pl.col("delay_min").alias("last_delay_min"),
        )
    )
    horizon = pl.lit(at + timedelta(hours=horizon_h), dtype=UTC_TS)
    rem = (
        sched.join(pos, on="run_id", how="inner")
        .filter((pl.col("seq") > pl.col("last_seq"))
                | ((pl.col("seq") == pl.col("last_seq")) & (pl.col("last_event") == "ARR")
                   & pl.col("sched_dep").is_not_null()))
        .with_columns(
            (pl.coalesce("sched_arr", "sched_dep")
             + pl.duration(minutes=pl.col("last_delay_min").fill_null(0).clip(lower_bound=0))).alias("_proj"),
        )
        .with_columns(
            pl.when(pl.col("station").is_in(st) & (pl.col("_proj") <= horizon))
            .then(pl.col("seq")).otherwise(None).max().over("run_id").alias("_last_corr"),
        )
        .filter(pl.col("_last_corr").is_not_null() & (pl.col("seq") <= pl.col("_last_corr")))
    )
    stops = rem.select(STOP_COLS).sort("run_id", "seq")
    last_sd = sched.select("run_id", pl.col("seq").alias("last_seq"), pl.col("sched_dep").alias("last_sched_dep"))
    position = (
        pos.join(stops.select("run_id").unique(), on="run_id", how="semi")
        .join(last_sd, on=["run_id", "last_seq"], how="left")
        .sort("run_id")
    )
    return Snapshot(at=at, stops=stops, position=position.select(POS_COLS + ["last_sched_dep"]), stations=st)
