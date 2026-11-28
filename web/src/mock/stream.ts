// In-browser stand-in for the API's replay session + SSE stream (mock mode only).
import type { CrowdReport, ReplaySession, StreamEvent, StreamEventType } from "../types";
import { MOCK_INFO, mockCorridorRuns } from "./engine";
import { mockAlertTick } from "./rider";
import { MOCK_LIVE } from "./liveMode";

interface Clock {
  at: number; // replay ms at wall anchor
  anchor: number; // wall ms
  speed: number;
  paused: boolean;
}

const sessions = new Map<string, Clock>();
let n = 0;

function now(c: Clock): number {
  return c.paused ? c.at : c.at + (Date.now() - c.anchor) * c.speed;
}

function view(id: string, c: Clock): ReplaySession {
  return { session_id: id, at: new Date(now(c)).toISOString(), speed: c.speed, paused: c.paused };
}

/** Current replay instant of a mock session (default start when unknown). */
export function mockSessionAt(id: string | null | undefined): string {
  const c = id ? sessions.get(id) : undefined;
  return c ? new Date(now(c)).toISOString() : MOCK_INFO.default_start;
}

/** Crowd reports waiting to go out as `crowd.report` events, per session (like the API's SSE). */
const crowdQueue = new Map<string, CrowdReport[]>();
export function mockPushCrowd(session: string | null | undefined, r: CrowdReport) {
  if (!session) return;
  crowdQueue.set(session, [...(crowdQueue.get(session) ?? []), r]);
}

export function mockCreateSession(start: string, speed: number, paused = false): ReplaySession {
  const id = `mock-${++n}`;
  const c: Clock = MOCK_LIVE
    ? { at: Date.now(), anchor: Date.now(), speed: 1, paused: false }
    : { at: Date.parse(start), anchor: Date.now(), speed, paused };
  sessions.set(id, c);
  return view(id, c);
}

export function mockPatchSession(id: string, patch: { at?: string; speed?: number; paused?: boolean }): ReplaySession {
  const c = sessions.get(id);
  if (!c) throw new Error("404 session");
  // like the server in LIVE mode: sessions follow the wall clock (HTTP 409 on seek/pause/speed)
  if (MOCK_LIVE) throw new Error("409 live sessions follow the wall clock");
  c.at = patch.at ? Date.parse(patch.at) : now(c);
  c.anchor = Date.now();
  if (patch.speed !== undefined) c.speed = patch.speed;
  if (patch.paused !== undefined) c.paused = patch.paused;
  return view(id, c);
}

type Listener = (e: MessageEvent) => void;

/** Minimal EventSource look-alike: emits `clock` every 500 ms and change events when trains move on. */
export class MockEventSource {
  onopen: ((e: Event) => void) | null = null;
  onerror: ((e: Event) => void) | null = null;
  readyState = 0;
  private listeners = new Map<string, Set<Listener>>();
  private timer: ReturnType<typeof setInterval> | null = null;
  private lastTiers = new Map<string, string>();
  private lastFrom = new Map<string, string>();

  constructor(private sessionId: string) {
    setTimeout(() => {
      this.readyState = 1;
      this.onopen?.(new Event("open"));
      this.tick();
      this.timer = setInterval(() => this.tick(), 500);
    }, 50);
  }

  addEventListener(type: string, fn: Listener) {
    if (!this.listeners.has(type)) this.listeners.set(type, new Set());
    this.listeners.get(type)!.add(fn);
  }

  removeEventListener(type: string, fn: Listener) {
    this.listeners.get(type)?.delete(fn);
  }

  close() {
    this.readyState = 2;
    if (this.timer) clearInterval(this.timer);
  }

  private emit(ev: StreamEvent) {
    const msg = new MessageEvent(ev.type, { data: JSON.stringify(ev) });
    this.listeners.get(ev.type)?.forEach((fn) => fn(msg));
  }

  private tick() {
    const c = sessions.get(this.sessionId);
    if (!c) return;
    const at = new Date(now(c)).toISOString();
    this.emit({ type: "clock", at, payload: { speed: c.speed, paused: c.paused } });
    for (const r of mockCorridorRuns(at)) {
      const prevTier = this.lastTiers.get(r.run_id);
      const prevFrom = this.lastFrom.get(r.run_id);
      if (prevTier !== undefined && prevTier !== r.tier) {
        const type: StreamEventType = "freshness.changed";
        this.emit({ type, at, run_id: r.run_id, payload: { from: prevTier, to: r.tier } });
      }
      if (prevFrom !== undefined && prevFrom !== r.from_station) {
        this.emit({ type: "forecast.revised", at, run_id: r.run_id, payload: { station: r.from_station } });
      }
      this.lastTiers.set(r.run_id, r.tier);
      this.lastFrom.set(r.run_id, r.from_station);
    }
    for (const r of crowdQueue.get(this.sessionId) ?? []) {
      this.emit({ type: "crowd.report", at, run_id: r.run_id, payload: r as unknown as Record<string, unknown> });
    }
    crowdQueue.delete(this.sessionId);
    for (const a of mockAlertTick(this.sessionId, at)) {
      this.emit({ type: "alert", at, run_id: a.run_id, payload: a as unknown as Record<string, unknown> });
    }
  }
}
