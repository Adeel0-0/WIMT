import { describe, expect, it } from "vitest";
import { delayColor, markerPaint, tierStyle, TIERS } from "./tier";

describe("tier styling", () => {
  it("FRESH is solid, AGING outlined, STALE dashed, DARK grey", () => {
    expect(markerPaint("FRESH", 10)).toMatchObject({ fill: "var(--delay-1)", stroke: "var(--delay-1)", dash: undefined });
    expect(markerPaint("AGING", 10)).toMatchObject({ fill: "var(--surface)", stroke: "var(--delay-1)", dash: undefined });
    const stale = markerPaint("STALE", 10);
    expect(stale.fill).toBe("var(--surface)");
    expect(stale.dash).toBeTruthy();
    expect(markerPaint("DARK", 10)).toMatchObject({ fill: "var(--grey-marker)", stroke: "var(--grey-marker-edge)" });
  });
  it("only FRESH/AGING/STALE carry an ETA", () => {
    expect(TIERS.filter((t) => tierStyle(t).hasEta)).toEqual(["FRESH", "AGING", "STALE"]);
  });
  it("every tier has a label and a plain meaning", () => {
    for (const t of TIERS) {
      expect(tierStyle(t).label.length).toBeGreaterThan(2);
      expect(tierStyle(t).meaning.length).toBeGreaterThan(10);
    }
  });
});

describe("delayColor (sequential)", () => {
  it("buckets by minutes late, early counts as on time", () => {
    expect(delayColor(-4)).toBe("var(--delay-0)");
    expect(delayColor(5)).toBe("var(--delay-0)");
    expect(delayColor(5.1)).toBe("var(--delay-1)");
    expect(delayColor(30)).toBe("var(--delay-2)");
    expect(delayColor(59)).toBe("var(--delay-3)");
    expect(delayColor(240)).toBe("var(--delay-4)");
  });
  it("unknown delay is grey", () => {
    expect(delayColor(null)).toBe("var(--grey-marker)");
    expect(delayColor(undefined)).toBe("var(--grey-marker)");
  });
});
