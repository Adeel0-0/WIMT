import { describe, expect, it } from "vitest";
import { initialStream, parseStreamData, RECENT_CAP, streamReducer, touchesRun, type StreamState } from "./stream";
import type { StreamEvent } from "../types";

const ev = (e: Partial<StreamEvent>): StreamEvent => ({ type: "clock", at: "2026-11-20T02:30:00Z", ...e });

describe("streamReducer", () => {
  it("tracks connection state", () => {
    let s = streamReducer(initialStream, { kind: "connect" });
    expect(s.conn).toBe("connecting");
    s = streamReducer(s, { kind: "open" });
    expect(s.conn).toBe("open");
    s = streamReducer(s, { kind: "error" });
    expect(s.conn).toBe("reconnecting");
    expect(s.errors).toBe(1);
    s = streamReducer(s, { kind: "open" });
    expect(s.errors).toBe(0);
    expect(streamReducer(s, { kind: "close" }).conn).toBe("closed");
  });

  it("clock ticks move the clock (also backwards after a seek) without a data version bump", () => {
    let s = streamReducer(initialStream, { kind: "event", event: ev({ at: "2026-11-20T03:00:00Z" }) });
    s = streamReducer(s, { kind: "event", event: ev({ at: "2026-11-20T01:00:00Z" }) });
    expect(s.at).toBe("2026-11-20T01:00:00Z");
    expect(s.version).toBe(0);
  });

  it("change events bump the global and per-run versions", () => {
    const a = streamReducer(initialStream, { kind: "event", event: ev({ type: "forecast.revised", run_id: "12704:2026-11-20" }) });
    const b = streamReducer(a, { kind: "event", event: ev({ type: "freshness.changed", run_id: "12704:2026-11-20" }) });
    const c = streamReducer(b, { kind: "event", event: ev({ type: "run.status", run_id: "12841:2026-11-20" }) });
    expect(c.version).toBe(3);
    expect(c.runVersions["12704:2026-11-20"]).toBe(2);
    expect(touchesRun(c, b, "12841:2026-11-20")).toBe(true);
    expect(touchesRun(c, b, "12704:2026-11-20")).toBe(false);
    expect(touchesRun(c, b, null)).toBe(false);
  });

  it("change events never move the clock backwards", () => {
    let s: StreamState = streamReducer(initialStream, { kind: "event", event: ev({ at: "2026-11-20T05:00:00Z" }) });
    s = streamReducer(s, { kind: "event", event: ev({ type: "observation.received", at: "2026-11-20T04:00:00Z" }) });
    expect(s.at).toBe("2026-11-20T05:00:00Z");
  });

  it("keeps a capped newest-first list of recent changes", () => {
    let s = initialStream;
    for (let i = 0; i < RECENT_CAP + 3; i++) {
      s = streamReducer(s, { kind: "event", event: ev({ type: "forecast.revised", run_id: `r${i}` }) });
    }
    expect(s.recent).toHaveLength(RECENT_CAP);
    expect(s.recent[0].run_id).toBe(`r${RECENT_CAP + 2}`);
  });
});

describe("parseStreamData", () => {
  it("parses a StreamEvent payload, filling defaults", () => {
    expect(parseStreamData("clock", '{"type":"clock","at":"2026-11-20T02:30:00Z"}')).toEqual({
      type: "clock",
      at: "2026-11-20T02:30:00Z",
      run_id: null,
      payload: {},
    });
  });
  it("uses the SSE event name when the body has no type", () => {
    expect(parseStreamData("run.status", '{"at":"2026-11-20T02:30:00Z","run_id":"x"}')?.type).toBe("run.status");
  });
  it("returns null for malformed data", () => {
    expect(parseStreamData("clock", "nope")).toBeNull();
    expect(parseStreamData("clock", '{"type":"clock"}')).toBeNull();
  });
});
