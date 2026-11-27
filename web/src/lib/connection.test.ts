import { describe, expect, it } from "vitest";
import type { ConnectionView } from "../types";
import { MARGINS_ONLY, connectionStyle, connectionTimeline, marginText, probabilityText } from "./connection";

const T = (hm: string) => `2026-11-20T${hm}:00Z`;

const view = (p: Partial<ConnectionView> = {}): ConnectionView => ({
  station: "BZA",
  walk_min: 10,
  inbound: {
    fc_id: "f1",
    issued_at: T("08:00"),
    tier: "FRESH",
    eta: T("09:05"),
    window: { lo: T("09:00"), hi: T("09:10") },
    carry_forward: null,
  },
  outbound_dep_lo: T("09:30"),
  outbound_dep_hi: T("09:40"),
  outbound_sched_dep: T("09:30"),
  margin_worst_min: 10,
  margin_best_min: 30,
  label: "comfortable",
  basis: "margins",
  tier: "FRESH",
  backups: [],
  explanation: "",
  ...p,
});

describe("connection timeline geometry", () => {
  it("places inbound, walk and outbound on one increasing axis with 5-minute padding", () => {
    const g = connectionTimeline(view(), 500, 10)!;
    expect(g).not.toBeNull();
    // domain: 08:55 .. 09:45 (5 min of air, snapped to 5 min)
    expect(new Date(g.domain[0]).toISOString()).toBe(T("08:55").replace(":00Z", ":00.000Z"));
    expect(new Date(g.domain[1]).toISOString()).toBe(T("09:45").replace(":00Z", ":00.000Z"));
    expect(g.inbound.x0).toBeGreaterThanOrEqual(10);
    expect(g.inbound.x0).toBeLessThan(g.inbound.x1);
    // walk starts at the LATE end of the arrival window and lasts walk_min
    expect(g.walk.x0).toBeCloseTo(g.inbound.x1, 6);
    expect(g.walk.t1 - g.walk.t0).toBe(10 * 60_000);
    expect(g.outbound.x1).toBeLessThanOrEqual(490 + 1e-9);
    // 50 min over 480 px: 9.6 px per min, walk = 96 px
    expect(g.walk.x1 - g.walk.x0).toBeCloseTo(96, 6);
    expect(g.schedX).toBeCloseTo(g.outbound.x0, 6);
  });

  it("marks a positive worst-case gap and an overlap", () => {
    const ok = connectionTimeline(view(), 500)!;
    expect(ok.gap.positive).toBe(true);
    expect(ok.gap.t1 - ok.gap.t0).toBe(10 * 60_000); // 09:20 walk end -> 09:30 dep lo
    const bad = connectionTimeline(view({ outbound_dep_lo: T("09:15"), outbound_dep_hi: T("09:25") }), 500)!;
    expect(bad.gap.positive).toBe(false);
    expect(bad.gap.x0).toBeLessThan(bad.gap.x1);
  });

  it("ticks are evenly spaced inside the axis", () => {
    const g = connectionTimeline(view(), 500)!;
    expect(g.ticks.length).toBeGreaterThan(2);
    const d = g.ticks[1].x - g.ticks[0].x;
    for (let i = 1; i < g.ticks.length; i++) expect(g.ticks[i].x - g.ticks[i - 1].x).toBeCloseTo(d, 6);
  });

  it("falls back to the ETA / schedule, and returns null without times", () => {
    const g = connectionTimeline(view({ inbound: { ...view().inbound!, window: null }, outbound_dep_lo: null, outbound_dep_hi: null }), 400)!;
    expect(g.inbound.x0).toBe(g.inbound.x1);
    expect(g.outbound.x0).toBe(g.outbound.x1);
    expect(connectionTimeline(view({ inbound: null }), 400)).toBeNull();
    expect(connectionTimeline(view({ outbound_dep_lo: null, outbound_dep_hi: null, outbound_sched_dep: null }), 400)).toBeNull();
  });
});

describe("label styles and wording", () => {
  it("maps every label to a tone, word and non-colour glyph", () => {
    expect(connectionStyle("comfortable")).toMatchObject({ tone: "ok", text: "Comfortable" });
    expect(connectionStyle("tight")).toMatchObject({ tone: "tight", text: "Tight" });
    expect(connectionStyle("at_risk")).toMatchObject({ tone: "risk", text: "At risk" });
    expect(connectionStyle("missed")).toMatchObject({ tone: "missed", text: "Missed" });
    expect(connectionStyle("unknown")).toMatchObject({ tone: "unknown", text: "Unknown" });
    expect(connectionStyle("garbage").tone).toBe("unknown");
    expect(connectionStyle(null).tone).toBe("unknown");
    const glyphs = new Set(["comfortable", "tight", "at_risk", "missed", "unknown"].map((l) => connectionStyle(l).glyph));
    expect(glyphs.size).toBe(5);
  });

  it("shows a percentage only with paired history, with its count", () => {
    expect(probabilityText({ basis: "paired_history", paired_success_rate: 0.92, paired_n: 25 })).toBe("Based on 25 past days: 92% made it");
    expect(probabilityText({ basis: "paired_history", paired_success_rate: 1, paired_n: 1 })).toBe("Based on 1 past day: 100% made it");
  });

  it("says 'Margins only — not a probability' otherwise, even if a rate sneaks in", () => {
    expect(MARGINS_ONLY).toBe("Margins only — not a probability");
    expect(probabilityText({ basis: "margins", paired_success_rate: 0.8, paired_n: 10 })).toBe(MARGINS_ONLY);
    expect(probabilityText({ basis: "paired_history", paired_success_rate: null, paired_n: 10 })).toBe(MARGINS_ONLY);
    expect(probabilityText({ basis: "paired_history", paired_success_rate: 0.5, paired_n: 0 })).toBe(MARGINS_ONLY);
  });

  it("formats margins with a sign", () => {
    expect(marginText(12.4)).toBe("+12 min");
    expect(marginText(-4.6)).toBe("−5 min");
    expect(marginText(0)).toBe("0 min");
    expect(marginText(null)).toBe("—");
  });
});
