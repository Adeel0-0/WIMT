// Mock of GET /mode and POST /live/fetch (card C37), so the LIVE UI works without a server.
// Variant from ./liveMode: "live" (key + budget), "live-nokey", "live-exhausted"; "replay" = old server.
import type { BudgetStatus, LiveFetchResult, ModeInfo } from "../types";
import { CALIBRATION_NOTE_MOCK } from "./liveText";
import { MOCK_DAY, TRAINS } from "./engine";
import { MOCK_VARIANT, type MockVariant } from "./liveMode";

/**
 * Trains that are on the timetable but not yet in the lake: findRun says 404 until a live fetch
 * brings them in (every 4th mock train). Special numbers exercise the other answers:
 *   11111 -> not_running, 22222 -> budget, 33333 -> error, anything else unknown -> not_found.
 */
const NOT_YET = new Set(TRAINS.filter((_, i) => i % 4 === 3).map((t) => t.train_no));
const fetched = new Set<string>();

interface State {
  variant: MockVariant;
  used: number;
  detail: number;
  daily: number;
}
const state: State = { variant: MOCK_VARIANT, used: 0, detail: 0, daily: 900 };
resetMockLive(MOCK_VARIANT);

/** Test hook: switch variant and reset counters. */
export function resetMockLive(variant: MockVariant) {
  state.variant = variant;
  state.daily = 900;
  state.used = variant === "live-exhausted" ? 900 : 412;
  state.detail = variant === "live-exhausted" ? 400 : 57;
  fetched.clear();
}

function budget(): BudgetStatus {
  return {
    used_today: state.used,
    daily_budget: state.daily,
    detail_used_today: state.detail,
    remaining_month: 30000 - 9000 - state.used,
    exhausted: state.used >= state.daily,
    next_board_at: state.used >= state.daily ? null : new Date(Math.ceil(Date.now() / 600_000) * 600_000).toISOString(),
  };
}

export function mockMode(): ModeInfo {
  if (state.variant === "replay") {
    // an older server has no /mode route at all
    throw new Error("404 Not Found");
  }
  const key = state.variant !== "live-nokey";
  return {
    mode: "live",
    source: "railradar_live",
    now: new Date().toISOString(),
    key_configured: key,
    budget: key ? budget() : null,
    replay_url: "?mock=1",
    live_url: null,
    calibration_note: CALIBRATION_NOTE_MOCK,
  };
}

/** Whether mock findRun should pretend the run is not in the lake yet. */
export function mockNotYetInLake(trainNo: string): boolean {
  return state.variant !== "replay" && NOT_YET.has(trainNo) && !fetched.has(trainNo);
}

export function mockLiveFetch(trainNo: string): LiveFetchResult {
  const known = TRAINS.some((t) => t.train_no === trainNo);
  const runId = `${trainNo}:${MOCK_DAY}`;
  if (state.variant === "live-nokey") return { run_id: null, fetched: false, reason: "no_key" };
  if (known && !mockNotYetInLake(trainNo)) return { run_id: runId, fetched: false, reason: "cached" };
  if (trainNo === "22222" || state.used >= state.daily) return { run_id: null, fetched: false, reason: "budget" };
  state.used += 1;
  state.detail += 1;
  if (trainNo === "11111") return { run_id: null, fetched: true, reason: "not_running" };
  if (trainNo === "33333") return { run_id: null, fetched: false, reason: "error" };
  if (!known) return { run_id: null, fetched: true, reason: "not_found" };
  fetched.add(trainNo);
  return { run_id: runId, fetched: true, reason: "ok" };
}
