import { describe, expect, it } from "vitest";
import type { AlertEvent, StreamEvent, Subscription } from "../types";
import { TOAST_CAP, alertFromStream, alertsReducer, initialAlerts, isLiveSub } from "./alerts";
import { initialStream, streamReducer } from "./stream";

const alert = (id: string, at = "2026-11-20T03:00:00Z", sub = "s1"): AlertEvent => ({
  alert_id: id,
  sub_id: sub,
  at,
  kind: "eta_change",
  title: `12704 at BZA ${id}`,
  body: "ETA moved 12 min later",
  run_id: "12704:2026-11-20",
  station: "BZA",
  channel: "in_app",
  delivered: true,
  unsubscribe_url: "/api/v1/alerts/unsubscribe/tok",
});

const sub = (id: string): Subscription => ({
  sub_id: id,
  run_id: "12704:2026-11-20",
  station: "BZA",
  kind: "eta_change",
  threshold_min: 10,
  channel: "in_app",
  created_at: "2026-11-20T02:00:00Z",
  expires_at: "2026-11-20T09:00:00Z",
  state: "idle",
});

const sse = (payload: Record<string, unknown>): StreamEvent => ({ type: "alert", at: "2026-11-20T03:00:00Z", run_id: "12704:2026-11-20", payload });

describe("alerts reducer for SSE alert events", () => {
  it("parses the StreamEvent payload (bare or wrapped) and rejects junk", () => {
    expect(alertFromStream(sse(alert("a1") as unknown as Record<string, unknown>))?.alert_id).toBe("a1");
    expect(alertFromStream(sse({ alert: alert("a2") }))?.alert_id).toBe("a2");
    expect(alertFromStream(sse({ nope: 1 }))).toBeNull();
    expect(alertFromStream({ type: "clock", at: "2026-11-20T03:00:00Z" })).toBeNull();
  });

  it("an event adds to the list, bumps unread and pops a toast; duplicates are ignored", () => {
    let s = alertsReducer(initialAlerts, { kind: "event", alert: alert("a1") });
    expect(s.items.map((i) => i.alert_id)).toEqual(["a1"]);
    expect(s.unread).toBe(1);
    expect(s.toasts).toHaveLength(1);
    const same = alertsReducer(s, { kind: "event", alert: alert("a1") });
    expect(same).toBe(s);
    s = alertsReducer(s, { kind: "event", alert: alert("a2", "2026-11-20T03:05:00Z") });
    expect(s.items[0].alert_id).toBe("a2");
    expect(s.unread).toBe(2);
  });

  it("caps toasts, keeps the bell list, and read/dismiss work", () => {
    let s = initialAlerts;
    for (let i = 0; i < TOAST_CAP + 2; i++) s = alertsReducer(s, { kind: "event", alert: alert(`a${i}`, `2026-11-20T03:0${i}:00Z`) });
    expect(s.toasts).toHaveLength(TOAST_CAP);
    expect(s.items).toHaveLength(TOAST_CAP + 2);
    s = alertsReducer(s, { kind: "read" });
    expect(s.unread).toBe(0);
    s = alertsReducer(s, { kind: "dismiss", alertId: s.toasts[0].alert_id });
    expect(s.toasts).toHaveLength(TOAST_CAP - 1);
  });

  it("history from GET /alerts merges without toasts or unread", () => {
    let s = alertsReducer(initialAlerts, { kind: "event", alert: alert("a1", "2026-11-20T03:00:00Z") });
    s = alertsReducer(s, { kind: "loaded", items: [alert("a1"), alert("a0", "2026-11-20T02:00:00Z")] });
    expect(s.items.map((i) => i.alert_id)).toEqual(["a1", "a0"]);
    expect(s.unread).toBe(1);
    expect(s.toasts).toHaveLength(1);
  });

  it("unsubscribing removes the subscription and its toasts", () => {
    let s = alertsReducer(initialAlerts, { kind: "subs", subs: [sub("s1"), sub("s2")] });
    s = alertsReducer(s, { kind: "event", alert: alert("a1", undefined, "s1") });
    s = alertsReducer(s, { kind: "event", alert: alert("a2", undefined, "s2") });
    expect(isLiveSub(s.subs, "s1")).toBe(true);
    s = alertsReducer(s, { kind: "unsubscribed", subId: "s1" });
    expect(isLiveSub(s.subs, "s1")).toBe(false);
    expect(s.toasts.map((t) => t.sub_id)).toEqual(["s2"]);
    expect(s.items).toHaveLength(2); // history stays, its button then reads "Unsubscribed"
  });

  it("alert stream events do not trigger train-data reloads; crowd.report bumps the crowd version", () => {
    const a = streamReducer(initialStream, { kind: "event", event: sse(alert("a1") as unknown as Record<string, unknown>) });
    expect(a.version).toBe(0);
    expect(a.recent).toHaveLength(0);
    const c = streamReducer(a, { kind: "event", event: { type: "crowd.report", at: "2026-11-20T03:00:00Z" } });
    expect(c.crowdVersion).toBe(1);
    expect(c.version).toBe(0);
  });
});
