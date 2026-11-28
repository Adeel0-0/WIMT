import type { StreamEvent } from "../types";

export type ConnState = "idle" | "connecting" | "open" | "reconnecting" | "closed";

export interface StreamState {
  conn: ConnState;
  /** Latest replay instant seen on the stream (clock or any event). */
  at: string | null;
  /** Bumps on every change event (anything but `clock`). */
  version: number;
  /** Per-run change counter, so an open run panel refreshes only when its run changed. */
  runVersions: Record<string, number>;
  /** Most recent change events, newest first (capped). */
  recent: StreamEvent[];
  errors: number;
  /** Bumps on `crowd.report` events so the twin's crowd overlay reloads. */
  crowdVersion: number;
}

export type StreamAction =
  | { kind: "connect" }
  | { kind: "open" }
  | { kind: "error" }
  | { kind: "close" }
  | { kind: "event"; event: StreamEvent };

export const RECENT_CAP = 8;

export const initialStream: StreamState = {
  conn: "idle",
  at: null,
  version: 0,
  runVersions: {},
  recent: [],
  errors: 0,
  crowdVersion: 0,
};

function later(a: string | null, b: string): string {
  if (!a) return b;
  return Date.parse(b) >= Date.parse(a) ? b : a;
}

export function streamReducer(state: StreamState, action: StreamAction): StreamState {
  switch (action.kind) {
    case "connect":
      return { ...state, conn: state.conn === "open" ? "open" : "connecting" };
    case "open":
      return { ...state, conn: "open", errors: 0 };
    case "error":
      // EventSource retries by itself; we show "reconnecting" until it opens again.
      return { ...state, conn: "reconnecting", errors: state.errors + 1 };
    case "close":
      return { ...state, conn: "closed" };
    case "event": {
      const ev = action.event;
      if (ev.type === "clock") {
        // A clock tick may move backwards when the user scrubs; take it as given.
        return { ...state, conn: "open", at: ev.at };
      }
      // Alerts are handled by the alerts reducer (lib/alerts.ts); they change no train data.
      if (ev.type === "alert") return { ...state, conn: "open" };
      if (ev.type === "crowd.report") return { ...state, conn: "open", crowdVersion: state.crowdVersion + 1 };
      const runVersions = ev.run_id
        ? { ...state.runVersions, [ev.run_id]: (state.runVersions[ev.run_id] ?? 0) + 1 }
        : state.runVersions;
      return {
        ...state,
        conn: "open",
        at: later(state.at, ev.at),
        version: state.version + 1,
        runVersions,
        recent: [ev, ...state.recent].slice(0, RECENT_CAP),
      };
    }
    default:
      return state;
  }
}

/** Parse one SSE `data:` payload; returns null for malformed input instead of throwing. */
export function parseStreamData(type: string, data: string): StreamEvent | null {
  try {
    const obj = JSON.parse(data) as Partial<StreamEvent>;
    if (!obj || typeof obj.at !== "string") return null;
    return { type: (obj.type ?? type) as StreamEvent["type"], at: obj.at, run_id: obj.run_id ?? null, payload: obj.payload ?? {} };
  } catch {
    return null;
  }
}

/** Does a change event require the open run panel to reload? */
export function touchesRun(state: StreamState, prev: StreamState, runId: string | null): boolean {
  if (!runId) return false;
  return (state.runVersions[runId] ?? 0) !== (prev.runVersions[runId] ?? 0);
}
