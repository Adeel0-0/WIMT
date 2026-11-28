// Live mode helpers (card C37). Pure functions so they can be unit-tested without a DOM.
import type { BudgetStatus, LiveFetchReason, LiveFetchResult, ModeInfo } from "../types";
import { formatIST } from "./time";
import { parseUrlState, serialiseUrlState } from "./urlState";

/** What we assume when the server has no /mode route (older server) or does not answer. */
export function replayMode(now: string = new Date().toISOString()): ModeInfo {
  return {
    mode: "replay",
    source: "pjay-in",
    now,
    key_configured: false,
    budget: null,
    replay_url: null,
    live_url: null,
    calibration_note: null,
  };
}

/** Accept whatever the server sent and fill gaps; anything that is not clearly "live" is replay. */
export function normaliseMode(raw: unknown): ModeInfo {
  const o = (raw ?? {}) as Partial<ModeInfo>;
  const base = replayMode();
  const common = {
    ...base,
    now: typeof o.now === "string" && !Number.isNaN(Date.parse(o.now)) ? o.now : base.now,
    replay_url: typeof o.replay_url === "string" && o.replay_url ? o.replay_url : null,
    live_url: typeof o.live_url === "string" && o.live_url ? o.live_url : null,
  };
  if (o.mode !== "live") return common;
  return {
    ...common,
    mode: "live",
    source: typeof o.source === "string" && o.source ? o.source : "railradar_live",
    key_configured: o.key_configured === true,
    budget: o.budget && typeof o.budget === "object" ? (o.budget as BudgetStatus) : null,
    calibration_note: typeof o.calibration_note === "string" && o.calibration_note ? o.calibration_note : null,
  };
}

const LOOPBACK_HOSTS = new Set(["localhost", "127.0.0.1", "[::1]"]);

/** Switch to the current train's live run without carrying over the replay clock. */
export function goLiveHref(configuredUrl: string | null, page: URL, train: string | undefined, mock: boolean): string | undefined {
  const localUrl = LOOPBACK_HOSTS.has(page.hostname) && page.port !== "8011" ? `http://${page.hostname}:8011/` : null;
  const destination = mock ? "?mock=live" : configuredUrl ?? localUrl;
  if (!destination) return undefined;

  try {
    const url = new URL(destination, page);
    if (url.protocol !== "http:" && url.protocol !== "https:") return undefined;
    url.search = serialiseUrlState({ train }, url.search);
    return url.href;
  } catch {
    return undefined;
  }
}

/** An ordinary home visit opens Live. An explicit replay or a shared replay clock stays put. */
export function liveHomeHref(mode: ModeInfo, page: URL, mock: boolean): string | undefined {
  if (mode.mode === "live" || mock || page.pathname !== "/" || (page.hash && page.hash !== "#/")) return undefined;
  const state = parseUrlState(page.search);
  if (page.searchParams.has("replay") || state.day || state.t || state.paused !== undefined || state.speed !== undefined) return undefined;
  return goLiveHref(mode.live_url, page, state.train, false);
}

/** An automatically discovered local Live server is optional when running Replay on its own. */
export async function localLiveAvailable(href: string): Promise<boolean> {
  try {
    await fetch(new URL("/readyz", href), { mode: "no-cors", cache: "no-store", signal: AbortSignal.timeout(1500) });
    return true;
  } catch {
    return false;
  }
}

/** Preserve any configured path or query while making the Replay link an explicit mode choice. */
export function replayHref(href: string): string {
  const hashIndex = href.indexOf("#");
  const hash = hashIndex < 0 ? "" : href.slice(hashIndex);
  const pathAndQuery = hashIndex < 0 ? href : href.slice(0, hashIndex);
  const queryIndex = pathAndQuery.indexOf("?");
  const path = queryIndex < 0 ? pathAndQuery : pathAndQuery.slice(0, queryIndex);
  const query = new URLSearchParams(queryIndex < 0 ? "" : pathAndQuery.slice(queryIndex + 1));
  query.set("replay", "1");
  return `${path}?${query}${hash}`;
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
  const usage = `${b.used_today} of ${b.daily_budget} WIMT calls used today.`;
  const remaining = b.remaining_month == null ? "" : ` RailRadar reports ${b.remaining_month} calls left this billing period.`;
  return usage + remaining;
}

export function budgetPauseText(b: BudgetStatus): string {
  return b.used_today >= b.daily_budget
    ? `${BUDGET_EXHAUSTED_TEXT}. WIMT’s daily cap resets at midnight IST.`
    : "Live data paused: RailRadar billing-period allowance is low or exhausted.";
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
