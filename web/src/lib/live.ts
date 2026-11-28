// Live mode helpers (card C37). Pure functions so they can be unit-tested without a DOM.
import type { BudgetStatus, LiveFetchReason, LiveFetchResult, ModeInfo } from "../types";
import { formatIST } from "./time";

/** What we assume when the server has no /mode route (older server) or does not answer. */
export function replayMode(now: string = new Date().toISOString()): ModeInfo {
  return {
    mode: "replay",
    source: "pjay-in",
    now,
    key_configured: false,
    budget: null,
    replay_url: null,
    calibration_note: null,
  };
}

/** Accept whatever the server sent and fill gaps; anything that is not clearly "live" is replay. */
export function normaliseMode(raw: unknown): ModeInfo {
  const o = (raw ?? {}) as Partial<ModeInfo>;
  const base = replayMode();
  if (o.mode !== "live") return { ...base, ...pickStrings(o), mode: "replay" };
  return {
    mode: "live",
    source: typeof o.source === "string" && o.source ? o.source : "railradar_live",
    now: typeof o.now === "string" && !Number.isNaN(Date.parse(o.now)) ? o.now : base.now,
    key_configured: o.key_configured === true,
    budget: o.budget && typeof o.budget === "object" ? (o.budget as BudgetStatus) : null,
    replay_url: typeof o.replay_url === "string" && o.replay_url ? o.replay_url : null,
    calibration_note: typeof o.calibration_note === "string" && o.calibration_note ? o.calibration_note : null,
  };
}

function pickStrings(o: Partial<ModeInfo>): Partial<ModeInfo> {
  const out: Partial<ModeInfo> = {};
  if (typeof o.replay_url === "string" && o.replay_url) out.replay_url = o.replay_url;
  if (typeof o.live_url === "string" && o.live_url) out.live_url = o.live_url;
  if (typeof o.now === "string" && !Number.isNaN(Date.parse(o.now))) out.now = o.now;
  return out;
}

/** GET /mode with the replay fallback: a missing route (404/405), a network error or bad JSON all mean replay. */
export async function resolveMode(fetchMode: () => Promise<unknown>): Promise<ModeInfo> {
  try {
    return normaliseMode(await fetchMode());
  } catch {
    return replayMode();
  }
}

/** Display name of the live data source ("railradar_live" -> "RailRadar"). */
export function sourceLabel(source: string): string {
  return /railradar/i.test(source) ? "RailRadar" : source || "RailRadar";
}

export const NO_KEY_TEXT = "Live data is not connected yet. Add a RailRadar API key on the server.";
export const BUDGET_EXHAUSTED_TEXT = "Live data paused: daily limit reached";

/**
 * Plain message for a POST /live/fetch answer, or null when the run should simply open
 * ("ok"/"cached" with a run id).
 */
export function liveFetchMessage(res: Pick<LiveFetchResult, "reason" | "run_id">, trainNo: string): string | null {
  const reason: LiveFetchReason = res.reason;
  if ((reason === "ok" || reason === "cached") && res.run_id) return null;
  switch (reason) {
    case "budget":
      return "Live lookups are used up for today.";
    case "not_running":
      return `Train ${trainNo} doesn't run today.`;
    case "not_found":
    case "ok":
    case "cached":
      return `No train ${trainNo}.`;
    case "no_key":
      return `Could not get live data for ${trainNo}: ${NO_KEY_TEXT}`;
    case "error":
    default:
      return `Could not get live data for ${trainNo} right now. Try again in a minute.`;
  }
}

/** Budget line for the "Live data" popover. */
export function budgetText(b: BudgetStatus | null): string {
  if (!b) return "Call budget not reported by the server.";
  if (b.exhausted) return `${BUDGET_EXHAUSTED_TEXT} (${b.used_today} of ${b.daily_budget} calls used today).`;
  return `${b.used_today} of ${b.daily_budget} live calls used today.`;
}

/**
 * Text for the polite live region next to the ticking clock. It changes only when the IST minute
 * changes, so a screen reader hears "14:05 IST" once a minute, never every second.
 */
export function clockAnnouncement(iso: string): string {
  return `${formatIST(iso)} IST`;
}

/** Next announcement given the previous one: unchanged within the same minute. */
export function nextAnnouncement(prev: string | null, iso: string): string {
  const now = clockAnnouncement(iso);
  return prev === now ? prev : now;
}
