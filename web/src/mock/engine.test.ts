import { describe, expect, it } from "vitest";
import { MOCK_INFO, mockBoard, mockCorridorRuns, mockHistory, mockHold, mockRunView } from "./engine";
import { normaliseScoreboard } from "../api/client";

describe("mock engine shapes", () => {
  const at = MOCK_INFO.default_start;
  it("has trains on the corridor at the default start, positions inside the corridor", () => {
    const runs = mockCorridorRuns(at);
    expect(runs.length).toBeGreaterThan(2);
    for (const r of runs) {
      expect(r.position).toBeGreaterThanOrEqual(0);
      expect(r.position).toBeLessThanOrEqual(178);
      expect(r.run_id).toContain(":");
    }
  });
  it("never reveals an actual arrival after the as-of time; no ETA when DARK", () => {
    for (const r of mockCorridorRuns(at)) {
      const v = mockRunView(r.run_id, at);
      for (const s of v.stops) {
        if (s.actual_arr) expect(Date.parse(s.actual_arr)).toBeLessThanOrEqual(Date.parse(at));
        if (s.forecast && (s.forecast.tier === "DARK" || s.forecast.tier === "EXCEPTION")) expect(s.forecast.eta).toBeNull();
      }
    }
  });
  it("history, board and hold return rows", () => {
    const r = mockCorridorRuns(at)[0];
    const v = mockRunView(r.run_id, at);
    const last = v.stops[v.stops.length - 1];
    expect(Array.isArray(mockHistory(r.run_id, last.seq, at))).toBe(true);
    expect(mockBoard("BZA", at, 120).length).toBeGreaterThan(0);
    expect(mockHold(at, r.run_id, last.station, 10).every((h) => h.hypothetical)).toBe(true);
  });
});

describe("normaliseScoreboard", () => {
  it("finds lag-stress rows under any key", () => {
    const rows = [{ evidence_age_min: 0, mae_lgbm_q: 8.8 }];
    expect(normaliseScoreboard({ tables: {}, lag_stress_v2: rows }).lag_stress).toEqual(rows);
    expect(normaliseScoreboard({ tables: {}, lag: { columns: [], rows } }).lag_stress).toEqual(rows);
    expect(normaliseScoreboard(null).lag_stress).toEqual([]);
  });
});
