import type {
  AlertEvent,
  Backup,
  BoardRow,
  ChatRequest,
  ChatResponse,
  ConnectionRequest,
  ConnectionView,
  CrowdReport,
  CrowdReportRequest,
  HandoffRequest,
  HandoffView,
  Subscription,
  SubscriptionRequest,
  Cell,
  CorridorStation,
  ExplainView,
  HoldRequest,
  HoldRow,
  ReplayInfo,
  ReplaySession,
  RunSummary,
  RunView,
  Scoreboard,
  ScoreTable,
  StopForecast,
  GeoRun,
  GeoStation,
  GeoTrack,
  LiveFetchResult,
  ModeInfo,
} from "../types";
import { createDedupe } from "../lib/dedupe";
import { resolveMode } from "../lib/live";

export interface StreamSource {
  onopen: ((e: Event) => void) | null;
  onerror: ((e: Event) => void) | null;
  addEventListener(type: string, fn: (e: MessageEvent) => void): void;
  close(): void;
}

export interface Api {
  mock: boolean;
  info(): Promise<ReplayInfo>;
  corridor(stations: string[]): Promise<CorridorStation[]>;
  corridorRuns(stations: string[], at: string, signal?: AbortSignal): Promise<RunSummary[]>;
  findRun(trainNo: string, date: string): Promise<{ run_id: string }>;
  run(runId: string, at: string, signal?: AbortSignal): Promise<RunView>;
  history(runId: string, seq: number, at: string, signal?: AbortSignal): Promise<StopForecast[]>;
  board(code: string, at: string, windowMin?: number, signal?: AbortSignal): Promise<BoardRow[]>;
  explain(fcId: string): Promise<ExplainView>;
  hold(req: HoldRequest): Promise<HoldRow[]>;
  scoreboard(): Promise<Scoreboard>;
  createSession(start: string, speed: number, paused?: boolean): Promise<ReplaySession>;
  patchSession(id: string, patch: { at?: string; speed?: number; paused?: boolean }): Promise<ReplaySession>;
  stream(sessionId: string, stations: string[]): StreamSource;
  // Phase 5: rider services. `session` = replay session id (the server's "now").
  connectionCandidates(runId: string, station: string, session: string | null, signal?: AbortSignal): Promise<Backup[]>;
  assessConnection(req: ConnectionRequest, session: string | null): Promise<ConnectionView>;
  subscribe(req: SubscriptionRequest): Promise<Subscription>;
  subscriptions(session: string | null, signal?: AbortSignal): Promise<Subscription[]>;
  unsubscribe(subId: string): Promise<void>;
  alerts(session: string | null, signal?: AbortSignal): Promise<AlertEvent[]>;
  chat(req: ChatRequest): Promise<ChatResponse>;
  crowdReport(req: CrowdReportRequest, session: string | null): Promise<CrowdReport>;
  crowdReports(session: string | null, stations: string[], signal?: AbortSignal): Promise<CrowdReport[]>;
  handoff(req: HandoffRequest, session: string | null): Promise<HandoffView>;
  // Phase 7: map (C31 routes).
  geoStations(stations: string[], signal?: AbortSignal): Promise<GeoStation[]>;
  geoTrack(stations: string[], signal?: AbortSignal): Promise<GeoTrack>;
  geoRuns(stations: string[], at: string, signal?: AbortSignal): Promise<GeoRun[]>;
  // Phase 8: live mode (tle/live/contract.py). `mode()` never rejects: an older server without
  // /mode, or any failure, resolves to replay.
  mode(): Promise<ModeInfo>;
  liveFetch(trainNo: string): Promise<LiveFetchResult>;
}

export class ApiError extends Error {
  /** `detail` is the server's own explanation (FastAPI `detail`), without the status prefix. */
  constructor(
    public status: number,
    message: string,
    public detail: string = message,
    /** Seconds from a `Retry-After` header (429), when given. */
    public retryAfter: number | null = null,
  ) {
    super(message);
  }
}

/** API prefix for the folder the page is served from, so one build works at "/" (→ /api/v1)
 * and under a mount such as "/replay/" (→ /replay/api/v1). Hash routes don't touch pathname. */
export function apiBase(pathname: string): string {
  return pathname.replace(/[^/]*$/, "") + "api/v1";
}

const BASE = apiBase(typeof location === "undefined" ? "/" : location.pathname);
const enc = encodeURIComponent;
/** Canonical ISO for `at` (stream events and session replies format instants differently), so
 * identical instants share one cache key. */
const isoAt = (at: string): string => {
  const ms = Date.parse(at);
  return enc(Number.isNaN(ms) ? at : new Date(ms).toISOString());
};

async function raw(path: string, init?: RequestInit): Promise<Response> {
  const res = await fetch(BASE + path, {
    ...init,
    headers: { Accept: "application/json", ...(init?.body ? { "Content-Type": "application/json" } : {}) },
  });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      detail = typeof body?.detail === "string" ? body.detail : JSON.stringify(body?.detail ?? body);
    } catch {
      /* body not JSON */
    }
    const ra = Number(res.headers.get("Retry-After"));
    throw new ApiError(res.status, `${res.status} ${detail}`, detail, Number.isFinite(ra) && ra > 0 ? ra : null);
  }
  return res;
}

async function j<T>(path: string, init?: RequestInit): Promise<T> {
  return (await (await raw(path, init)).json()) as T;
}

/** Shared in-flight/short-lived cache for idempotent GETs pinned to an explicit `at`. */
const getOnce = createDedupe(1500);
const gj = <T>(path: string, signal?: AbortSignal): Promise<T> => getOnce<T>(path, (s) => j<T>(path, { signal: s }), signal);
/** Static data (layout, coordinates, track): cached for 10 minutes. */
const staticOnce = createDedupe(600_000);
const sj = <T>(path: string, signal?: AbortSignal): Promise<T> => staticOnce<T>(path, (s) => j<T>(path, { signal: s }), signal);

const post = (body: unknown): RequestInit => ({ method: "POST", body: JSON.stringify(body) });
/** `?session=ID` (or `&session=ID`) when a replay session is known. */
const sess = (id: string | null, sep = "?") => (id ? `${sep}session=${enc(id)}` : "");

/** Accept whatever key the API uses for the lag-stress rows and return a stable shape. */
export function normaliseScoreboard(raw: unknown): Scoreboard {
  const obj = (raw ?? {}) as Record<string, unknown>;
  const tables = (obj.tables ?? {}) as Record<string, ScoreTable>;
  let lag: Record<string, Cell>[] = [];
  for (const [k, v] of Object.entries(obj)) {
    if (k === "tables" || k === "meta" || k === "live" || k === "source_file") continue;
    if (Array.isArray(v) && v.length && typeof v[0] === "object" && v[0] && "evidence_age_min" in v[0]) {
      lag = v as Record<string, Cell>[];
    } else if (v && typeof v === "object" && Array.isArray((v as ScoreTable).rows)) {
      const rows = (v as ScoreTable).rows;
      if (rows.length && "evidence_age_min" in rows[0]) lag = rows;
    }
  }
  const live = obj.live && typeof obj.live === "object" ? (obj.live as Scoreboard["live"]) : null;
  return {
    meta: (obj.meta ?? {}) as Record<string, unknown>,
    tables,
    lag_stress: lag,
    source_file: typeof obj.source_file === "string" ? obj.source_file : null,
    live,
  };
}

export const httpApi: Api = {
  mock: false,
  info: () => j("/replay/info"),
  corridor: (s) => sj(`/corridor?stations=${enc(s.join(","))}`),
  corridorRuns: (s, at, signal) =>
    gj(`/corridor/runs?stations=${enc(s.join(","))}&at=${isoAt(at)}`, signal),
  findRun: (no, date) => j(`/runs/find?train_no=${enc(no)}&date=${enc(date)}`),
  run: (id, at, signal) => gj(`/runs/${enc(id)}?at=${isoAt(at)}`, signal),
  history: (id, seq, at, signal) => gj(`/runs/${enc(id)}/stops/${seq}/history?at=${isoAt(at)}`, signal),
  board: (code, at, w = 120, signal) => gj(`/stations/${enc(code)}/board?at=${isoAt(at)}&window=${w}`, signal),
  explain: (fc) => j(`/forecasts/${enc(fc)}/explain`),
  hold: (req) => j(`/scenarios/hold`, { method: "POST", body: JSON.stringify(req) }),
  scoreboard: async () => normaliseScoreboard(await j("/scoreboard")),
  createSession: (start, speed, paused = false) =>
    j(`/replay/sessions`, { method: "POST", body: JSON.stringify({ start, speed, paused }) }),
  patchSession: (id, patch) => j(`/replay/sessions/${enc(id)}`, { method: "PATCH", body: JSON.stringify(patch) }),
  stream: (id, s) => new EventSource(`${BASE}/stream?session=${enc(id)}&stations=${enc(s.join(","))}`),
  connectionCandidates: (runId, station, session, signal) =>
    j(`/connections/candidates?run_id=${enc(runId)}&station=${enc(station)}${sess(session, "&")}`, { signal }),
  assessConnection: (req, session) => j(`/connections/assess${sess(session)}`, post(req)),
  subscribe: (req) => j(`/alerts/subscriptions${sess(req.session ?? null)}`, post(req)),
  subscriptions: (session, signal) => j(`/alerts/subscriptions${sess(session)}`, { signal }),
  unsubscribe: async (subId) => {
    await raw(`/alerts/subscriptions/${enc(subId)}`, { method: "DELETE" });
  },
  alerts: (session, signal) => j(`/alerts${sess(session)}`, { signal }),
  chat: (req) => j(`/chat${sess(req.session ?? null)}`, post(req)),
  crowdReport: (req, session) => j(`/crowd/reports${sess(session)}`, post(req)),
  crowdReports: (session, stations, signal) =>
    j(`/crowd/reports?stations=${enc(stations.join(","))}${sess(session, "&")}`, { signal }),
  handoff: (req, session) => j(`/handoff${sess(session)}`, post(req)),
  geoStations: (s, signal) => sj(`/geo/stations?stations=${enc(s.join(","))}`, signal),
  geoTrack: (s, signal) => sj(`/geo/track?stations=${enc(s.join(","))}`, signal),
  geoRuns: (s, at, signal) => gj(`/geo/runs?stations=${enc(s.join(","))}&at=${isoAt(at)}`, signal),
  mode: () => resolveMode(() => j("/mode")),
  liveFetch: (trainNo) => j(`/live/fetch`, post({ train_no: trainNo })),
};

/** Mock mode when VITE_MOCK=1 (or ?mock), or automatically when /healthz does not answer.
 * VITE_MOCK_MODE=live (or ?mock=live) makes the mock behave like a server in LIVE mode. */
export async function chooseApi(): Promise<Api> {
  if (import.meta.env.VITE_MOCK === "1" || new URLSearchParams(location.search).has("mock")) {
    return (await import("./mockApi")).mockApi;
  }
  try {
    const ctrl = new AbortController();
    const t = setTimeout(() => ctrl.abort(), 2500);
    const res = await fetch(`${BASE}/healthz`, { signal: ctrl.signal });
    clearTimeout(t);
    if (res.ok) return httpApi;
  } catch {
    /* fall through to mock */
  }
  return (await import("./mockApi")).mockApi;
}
