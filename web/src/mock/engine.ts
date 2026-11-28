// Deterministic mock engine: produces responses shaped exactly like docs/api-schemas.json so the
// UI works without the backend. Trains move along the BZA corridor on a fixed synthetic timetable;
// "truth" delays are hashed, forecasts are truth + noise. Clearly labelled as mock in the UI.
import type {
  BoardRow,
  CorridorStation,
  Evidence,
  ExplainView,
  HoldRow,
  ReplayInfo,
  RunSummary,
  RunView,
  StopForecast,
  StopView,
  Tier,
} from "../types";
import { EXPLAIN_NOTE } from "../types";
import { istDate } from "../lib/time";
import { MOCK_LIVE } from "./liveMode";

const MIN = 60_000;
/** Replay mock: one fixed day. Live mock (VITE_MOCK_MODE=live): today in IST, so wall time has trains. */
export const MOCK_DAY = MOCK_LIVE ? istDate(new Date().toISOString()) : "2026-11-20";
const DAY0 = Date.parse(MOCK_DAY + "T00:00:00+05:30");
const LAG_MIN = 2;

export const MOCK_CORRIDOR: CorridorStation[] = [
  { station: "NDD", offset_min: 0, is_junction: true },
  { station: "TDD", offset_min: 14 },
  { station: "EE", offset_min: 33 },
  { station: "BZA", offset_min: 72, is_junction: true },
  { station: "TEL", offset_min: 104, is_junction: true },
  { station: "BPP", offset_min: 127 },
  { station: "CLX", offset_min: 145 },
  { station: "OGL", offset_min: 178 },
];
const TOTAL = MOCK_CORRIDOR[MOCK_CORRIDOR.length - 1].offset_min;

export const MOCK_INFO: ReplayInfo = MOCK_LIVE
  ? {
      // live server: yesterday..today (IST), sessions run on the wall clock
      first_day: istDate(new Date(DAY0 - 12 * 60 * MIN).toISOString()),
      last_day: MOCK_DAY,
      default_start: new Date().toISOString(),
      corridor: MOCK_CORRIDOR,
    }
  : {
      first_day: "2026-11-14",
      last_day: "2026-11-23",
      default_start: new Date(DAY0 + 8 * 60 * MIN).toISOString(),
      corridor: MOCK_CORRIDOR,
    };

function hash(s: string): number {
  let h = 2166136261;
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return ((h >>> 0) % 100000) / 100000;
}

interface MockTrain {
  train_no: string;
  category: string;
  dir: "up" | "down";
  entryMin: number; // scheduled minute (IST, from service-day midnight) at the first corridor station in its direction
  delay0: number;
  drift: number; // extra minutes accumulated over the whole corridor
  reportsStopAfter: number | null; // index along its path after which no reports arrive (goes DARK)
  cancelled: boolean;
}

const CATS = ["SF Express", "Express", "MEMU", "SF Express", "Express", "Rajdhani", "Duronto"];

export const TRAINS: MockTrain[] = Array.from({ length: 40 }, (_, i) => {
  const dir: "up" | "down" = i % 2 === 0 ? "down" : "up";
  const base = dir === "down" ? 12700 : 12800;
  const no = String(base + 3 + i * 2 + (dir === "up" ? 1 : 0));
  const r = hash(no);
  return {
    train_no: no,
    category: CATS[i % CATS.length],
    dir,
    entryMin: Math.round(i * 36 + r * 25),
    delay0: Math.round(r < 0.2 ? r * 20 : r < 0.75 ? 5 + r * 30 : 30 + r * 70),
    drift: Math.round((hash(no + "d") - 0.35) * 24),
    reportsStopAfter: hash(no + "x") < 0.12 ? 2 : null,
    cancelled: hash(no + "c") < 0.03,
  };
});

const runId = (t: MockTrain) => `${t.train_no}:${MOCK_DAY}`;
const byRunId = (id: string) => TRAINS.find((t) => runId(t) === id) ?? null;

/** Stations in travel order for this train. */
function path(t: MockTrain): CorridorStation[] {
  return t.dir === "down" ? MOCK_CORRIDOR : [...MOCK_CORRIDOR].reverse();
}
function legMin(t: MockTrain, st: CorridorStation): number {
  return t.dir === "down" ? st.offset_min : TOTAL - st.offset_min;
}
function schedMs(t: MockTrain, k: number): number {
  return DAY0 + (t.entryMin + legMin(t, path(t)[k])) * MIN;
}
/** True (hidden) delay at path index k, minutes. */
function truthDelay(t: MockTrain, k: number): number {
  const n = path(t).length - 1;
  const jitter = (hash(t.train_no + ":" + k) - 0.5) * 6;
  return Math.max(-3, t.delay0 + (t.drift * k) / n + jitter);
}
function actualMs(t: MockTrain, k: number): number {
  return schedMs(t, k) + truthDelay(t, k) * MIN;
}
const DWELL = 2;

/** Last reported event visible at `at` (reports land LAG_MIN after occurring). */
function evidenceAt(t: MockTrain, at: number): Evidence | null {
  const p = path(t);
  let ev: Evidence | null = null;
  for (let k = 0; k < p.length; k++) {
    if (t.reportsStopAfter !== null && k > t.reportsStopAfter) break;
    const arr = actualMs(t, k);
    const dep = arr + DWELL * MIN;
    for (const [event, when] of [["ARR", arr], ["DEP", dep]] as const) {
      if (when + LAG_MIN * MIN <= at) {
        ev = {
          event,
          station: p[k].station,
          seq: k + 1,
          at: new Date(when).toISOString(),
          age_min: (at - when) / MIN,
          delay_min: Math.round((when - schedMs(t, k) - (event === "DEP" ? DWELL * MIN : 0)) / MIN),
          source: "mock",
          reported: true,
        };
      }
    }
  }
  return ev;
}

function tierFor(t: MockTrain, ev: Evidence | null): Tier {
  if (t.cancelled) return "EXCEPTION";
  if (!ev || ev.age_min > 60) return "DARK";
  if (ev.age_min <= 15) return "FRESH";
  return ev.age_min <= 45 ? "AGING" : "STALE";
}

function started(t: MockTrain, at: number) {
  return actualMs(t, 0) <= at;
}
function finished(t: MockTrain, at: number) {
  return actualMs(t, path(t).length - 1) + DWELL * MIN < at;
}

function forecastFor(t: MockTrain, k: number, at: number): StopForecast | null {
  const ev = evidenceAt(t, at);
  const tier = tierFor(t, ev);
  const sched = schedMs(t, k);
  const issued = ev ? Date.parse(ev.at) + LAG_MIN * MIN : at;
  const fc_id = `${runId(t)}|${k + 1}|${issued}`;
  const dLast = ev ? ev.delay_min : t.delay0;
  const cf = new Date(sched + dLast * MIN).toISOString();
  if (tier === "DARK" || tier === "EXCEPTION") {
    return {
      fc_id,
      issued_at: new Date(issued).toISOString(),
      tier,
      eta: null,
      window: null,
      carry_forward: tier === "DARK" ? cf : null,
      model: "lgbm_q_v2",
      overdue: false,
      reasons: tier === "DARK"
        ? ["No report for over an hour: showing schedule and last verified event only"]
        : ["Run cancelled or diverted"],
    };
  }
  const horizon = Math.max(0, (sched - at) / MIN);
  const truth = truthDelay(t, k);
  const noise = (hash(fc_id) - 0.5) * (3 + horizon * 0.08);
  const pred = truth + noise;
  const eta = sched + pred * MIN;
  const widen = tier === "FRESH" ? 1 : tier === "AGING" ? 1.35 : 1.7;
  const lo = eta - (3 + horizon * 0.09) * widen * MIN;
  const hi = eta + (5 + horizon * 0.13) * widen * MIN;
  const reasons = [
    `Last reported ${ev!.event === "ARR" ? "arrival" : "departure"} at ${ev!.station}, ${Math.round(ev!.age_min)} min ago`,
    `Running ${Math.round(dLast)} min ${dLast >= 0 ? "late" : "early"} at last report`,
  ];
  if (tier !== "FRESH") reasons.push(`Window widened: evidence is ${Math.round(ev!.age_min)} min old`);
  if (Math.abs(pred - dLast) >= 3)
    reasons.push(`Model expects the delay to ${pred > dLast ? "grow" : "shrink"} by ${Math.round(Math.abs(pred - dLast))} min by here`);
  return {
    fc_id,
    issued_at: new Date(issued).toISOString(),
    tier,
    eta: new Date(eta).toISOString(),
    window: { lo: new Date(lo).toISOString(), hi: new Date(hi).toISOString(), nominal: 0.8 },
    carry_forward: cf,
    model: "lgbm_q_v2",
    overdue: eta < at,
    reasons,
  };
}

function stopViews(t: MockTrain, at: number): StopView[] {
  const p = path(t);
  const ev = evidenceAt(t, at);
  let nextAssigned = false;
  return p.map((st, k) => {
    const arrReported = ev !== null && k + 1 <= ev.seq;
    const depReported = ev !== null && (k + 1 < ev.seq || (k + 1 === ev.seq && ev.event === "DEP"));
    const passed = arrReported && (depReported || k === p.length - 1);
    let status: StopView["status"] = passed ? "passed" : "upcoming";
    if (!passed && !nextAssigned) {
      status = "next";
      nextAssigned = true;
    }
    const sa = schedMs(t, k);
    return {
      seq: k + 1,
      station: st.station,
      sched_arr: k === 0 ? null : new Date(sa).toISOString(),
      sched_dep: k === p.length - 1 ? null : new Date(sa + DWELL * MIN).toISOString(),
      actual_arr: arrReported && k > 0 ? new Date(actualMs(t, k)).toISOString() : null,
      actual_dep: depReported ? new Date(actualMs(t, k) + DWELL * MIN).toISOString() : null,
      status,
      forecast: arrReported || k === 0 ? null : forecastFor(t, k, at),
    };
  });
}

export function mockRunView(id: string, atIso: string): RunView {
  const t = byRunId(id);
  if (!t) throw new Error(`404 run ${id}`);
  const at = Date.parse(atIso);
  const ev = evidenceAt(t, at);
  const status: RunView["status"] = t.cancelled
    ? "cancelled"
    : !started(t, at)
      ? "not_started"
      : finished(t, at)
        ? "completed"
        : "running";
  return {
    run_id: id,
    train_no: t.train_no,
    train_name: null,
    category: t.category,
    service_date: MOCK_DAY,
    as_of: atIso,
    status,
    tier: tierFor(t, ev),
    evidence: ev,
    stops: stopViews(t, at),
  };
}

export function mockCorridorRuns(atIso: string): RunSummary[] {
  const at = Date.parse(atIso);
  const out: RunSummary[] = [];
  for (const t of TRAINS) {
    if (!started(t, at) || finished(t, at)) continue;
    const p = path(t);
    // true position from hidden truth (the real engine interpolates from reports)
    let k = 0;
    while (k < p.length - 1 && actualMs(t, k + 1) <= at) k++;
    const depK = actualMs(t, k) + DWELL * MIN;
    let pos = p[k].offset_min;
    let atStation = true;
    if (k < p.length - 1 && at > depK) {
      const nextArr = actualMs(t, k + 1);
      const f = Math.min(1, Math.max(0, (at - depK) / (nextArr - depK)));
      pos = p[k].offset_min + (p[k + 1].offset_min - p[k].offset_min) * f;
      atStation = false;
    }
    const ev = evidenceAt(t, at);
    const tier = tierFor(t, ev);
    const next = k < p.length - 1 ? forecastFor(t, k + 1, at) : null;
    out.push({
      run_id: runId(t),
      train_no: t.train_no,
      category: t.category,
      direction: t.dir,
      from_station: p[k].station,
      to_station: k < p.length - 1 ? p[k + 1].station : null,
      position: Math.round(pos * 10) / 10,
      position_inferred: !atStation || !ev || ev.station !== p[k].station,
      delay_min: ev ? ev.delay_min : null,
      tier,
      next_eta: next?.eta ?? null,
    });
  }
  return out;
}

export function mockFindRun(trainNo: string, date?: string): { run_id: string } {
  const t = TRAINS.find((x) => x.train_no === trainNo);
  // the mock timetable has a single service day (MOCK_DAY)
  if (!t || (date && date !== MOCK_DAY)) throw new Error("404 no such run");
  return { run_id: runId(t) };
}

export function mockHistory(id: string, seq: number, atIso: string): StopForecast[] {
  const t = byRunId(id);
  if (!t) throw new Error(`404 run ${id}`);
  const at = Date.parse(atIso);
  const k = seq - 1;
  const p = path(t);
  const issues: number[] = [];
  for (let j = 0; j < Math.min(k, p.length); j++) {
    for (const off of [0, DWELL]) {
      const when = actualMs(t, j) + (off + LAG_MIN) * MIN;
      if (when <= at && (t.reportsStopAfter === null || j <= t.reportsStopAfter)) issues.push(when);
    }
  }
  return issues
    .map((w) => forecastFor(t, k, w))
    .filter((f): f is StopForecast => f !== null && f.eta !== null);
}

export function mockBoard(code: string, atIso: string, windowMin: number): BoardRow[] {
  const at = Date.parse(atIso);
  const rows: BoardRow[] = [];
  for (const t of TRAINS) {
    const k = path(t).findIndex((s) => s.station === code);
    if (k < 0) continue;
    const sa = schedMs(t, k);
    const act = actualMs(t, k);
    if (sa < at - 45 * MIN && act < at - 10 * MIN) continue;
    if (sa > at + windowMin * MIN) continue;
    const v = stopViews(t, at)[k];
    rows.push({
      run_id: runId(t),
      train_no: t.train_no,
      category: t.category,
      sched_arr: new Date(sa).toISOString(),
      actual_arr: v.actual_arr ?? null,
      forecast: v.forecast ?? null,
    });
  }
  return rows.sort((a, b) => Date.parse(a.sched_arr!) - Date.parse(b.sched_arr!));
}

const FEATURES = [
  "d_last",
  "evidence_age_min",
  "horizon_min",
  "hist_recovery_median",
  "hour_of_day",
  "stops_remaining",
  "sched_slack_min",
  "category",
];

export function mockExplain(fcId: string): ExplainView {
  const [rid, seqS] = fcId.split("|");
  const seq = Number(seqS) || 1;
  const t = byRunId(rid);
  const contributions = FEATURES.map((f) => {
    const r = hash(fcId + f);
    const minutes = Math.round((r - 0.45) * (f === "d_last" ? 14 : 7) * 10) / 10;
    const value: number | string | null =
      f === "category" ? t?.category ?? null : f === "hour_of_day" ? Math.floor(r * 24) : Math.round(r * 60);
    return { feature: f, value, minutes };
  }).sort((a, b) => Math.abs(b.minutes) - Math.abs(a.minutes));
  return {
    fc_id: fcId,
    run_id: rid,
    seq,
    changed: ["New report received since the previous forecast", "Evidence age reset to 2 min"],
    contributions: contributions.slice(0, 6),
    note: EXPLAIN_NOTE,
  };
}

export function mockHold(atIso: string, id: string, station: string, minutes: number): HoldRow[] {
  const at = Date.parse(atIso);
  const held = byRunId(id);
  if (!held) throw new Error(`404 run ${id}`);
  const rows: HoldRow[] = [];
  const hp = path(held);
  const hk = hp.findIndex((s) => s.station === station);
  if (hk < 0) return rows;
  for (let j = hk; j < hp.length; j++) {
    const base = actualMs(held, j) + (j === hk ? DWELL * MIN : 0);
    rows.push({
      run_id: id,
      station: hp[j].station,
      event: j === hk ? "DEP" : "ARR",
      eta_base: new Date(base).toISOString(),
      eta: new Date(base + minutes * MIN).toISOString(),
      delta_min: minutes,
      binding_constraint: j === hk ? `held at ${station}` : `own run time after hold at ${station}`,
      binding_run_id: id,
      hypothetical: true,
    });
  }
  // followers in the same direction that reach the hold station shortly after the held train leaves
  const holdDep = actualMs(held, hk) + DWELL * MIN;
  for (const t of TRAINS) {
    if (t === held || t.dir !== held.dir) continue;
    const k = path(t).findIndex((s) => s.station === station);
    const arr = actualMs(t, k);
    const gap = (arr - holdDep) / MIN;
    if (gap < 0 || gap > minutes + 6 || arr < at) continue;
    const delta = Math.max(0, Math.round((minutes + 5 - gap) * 10) / 10);
    if (delta <= 0) continue;
    for (let j = k; j < Math.min(k + 3, path(t).length); j++) {
      const base = actualMs(t, j);
      const d = Math.max(0, Math.round(delta * (1 - (j - k) * 0.3) * 10) / 10);
      if (d <= 0) continue;
      rows.push({
        run_id: runId(t),
        station: path(t)[j].station,
        event: "ARR",
        eta_base: new Date(base).toISOString(),
        eta: new Date(base + d * MIN).toISOString(),
        delta_min: d,
        binding_constraint: j === k ? `headway behind ${held.train_no} into ${station}` : "recovered running time",
        binding_run_id: runId(held),
        hypothetical: true,
      });
    }
  }
  return rows;
}
