import { describe, expect, it } from "vitest";
import { bearing, bounds, coordMap, interpolate, placeRun, projector, type LonLat } from "./geo";
import type { CorridorStation, RunSummary } from "../types";
import { MOCK_GEO_STATIONS, mockGeoRuns, mockGeoTrack } from "../mock/geo";
import { MOCK_CORRIDOR, MOCK_INFO } from "../mock/engine";

describe("bounds", () => {
  it("covers every point with padding", () => {
    const b = bounds([
      [80, 15.5],
      [81.5, 16.9],
      [80.6, 16.5],
    ], 0.1)!;
    expect(b[0][0]).toBeCloseTo(79.85);
    expect(b[1][0]).toBeCloseTo(81.65);
    expect(b[0][1]).toBeCloseTo(15.36);
    expect(b[1][1]).toBeCloseTo(17.04);
  });
  it("handles a single point and empty input", () => {
    const b = bounds([[80, 16]])!;
    expect(b[0][0]).toBeLessThan(80);
    expect(b[1][1]).toBeGreaterThan(16);
    expect(bounds([])).toBeNull();
    expect(bounds([[NaN, 1]])).toBeNull();
  });
});

describe("interpolate / bearing", () => {
  const a: LonLat = [80, 16];
  const b: LonLat = [81, 17];
  it("interpolates linearly and clamps", () => {
    expect(interpolate(a, b, 0.25)).toEqual([80.25, 16.25]);
    expect(interpolate(a, b, -1)).toEqual(a);
    expect(interpolate(a, b, 3)).toEqual(b);
    expect(interpolate(a, b, NaN)).toEqual(a);
  });
  it("gives compass bearings", () => {
    expect(bearing([80, 16], [80, 17])).toBeCloseTo(0);
    expect(bearing([80, 16], [81, 16])!).toBeCloseTo(90, 0);
    expect(bearing([80, 17], [80, 16])).toBeCloseTo(180);
    expect(bearing(a, a)).toBeNull();
  });
});

describe("placeRun", () => {
  const layout: CorridorStation[] = [
    { station: "A", offset_min: 0 },
    { station: "B", offset_min: 40 },
  ];
  const coords = new Map<string, LonLat>([
    ["A", [80, 16]],
    ["B", [81, 16]],
  ]);
  const run: RunSummary = {
    run_id: "1:2026-11-20",
    train_no: "1",
    direction: "down",
    from_station: "A",
    to_station: "B",
    position: 10,
    delay_min: 5,
    tier: "FRESH",
  };
  it("uses the schematic fraction between from and to", () => {
    const g = placeRun(run, layout, coords)!;
    expect(g.lon).toBeCloseTo(80.25);
    expect(g.lat).toBeCloseTo(16);
    expect(g.bearing_deg!).toBeCloseTo(90, 0);
    expect(g.tier).toBe("FRESH");
  });
  it("sits at the station when there is no next stop, null without coordinates", () => {
    expect(placeRun({ ...run, to_station: null }, layout, coords)).toMatchObject({ lon: 80, lat: 16, bearing_deg: null });
    expect(placeRun({ ...run, from_station: "Z" }, layout, coords)).toBeNull();
  });
});

describe("projector", () => {
  it("maps bounds into the box keeping north up", () => {
    const p = projector(
      [
        [80, 15],
        [81, 17],
      ],
      100,
      200,
    );
    const [x0, yN] = p([80, 17]);
    const [x1, yS] = p([81, 15]);
    expect(yN).toBeLessThan(yS);
    expect(x0).toBeLessThan(x1);
    for (const v of [x0, x1]) expect(v).toBeGreaterThanOrEqual(-1e-9), expect(v).toBeLessThanOrEqual(100 + 1e-9);
    for (const v of [yN, yS]) expect(v).toBeGreaterThanOrEqual(-1e-9), expect(v).toBeLessThanOrEqual(200 + 1e-9);
  });
});

describe("mock geo fixtures", () => {
  const codes = MOCK_CORRIDOR.map((c) => c.station);
  it("cover the corridor and keep its order in the track", () => {
    expect(MOCK_GEO_STATIONS.map((s) => s.station)).toEqual(codes);
    const t = mockGeoTrack(codes);
    expect(t.type).toBe("LineString");
    expect(t.coordinates).toEqual(MOCK_GEO_STATIONS.map((s) => [s.lon, s.lat]));
  });
  it("place every mock run inside the corridor bounds", () => {
    const runs = mockGeoRuns(codes, MOCK_INFO.default_start);
    expect(runs.length).toBeGreaterThan(0);
    const b = bounds(MOCK_GEO_STATIONS.map((s) => [s.lon, s.lat] as LonLat), 0)!;
    const m = coordMap(MOCK_GEO_STATIONS);
    expect(m.size).toBe(codes.length);
    for (const r of runs) {
      expect(r.lon).toBeGreaterThanOrEqual(b[0][0] - 1e-9);
      expect(r.lon).toBeLessThanOrEqual(b[1][0] + 1e-9);
      expect(r.lat).toBeGreaterThanOrEqual(b[0][1] - 1e-9);
      expect(r.lat).toBeLessThanOrEqual(b[1][1] + 1e-9);
    }
  });
});
