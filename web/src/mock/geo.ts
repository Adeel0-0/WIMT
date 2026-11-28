// Mock fixtures for the Phase 7 geo routes (shapes per tle/serve/contract.py GeoStation/GeoRun).
// Coordinates are approximate public locations of the BZA-corridor stations, for mock mode only.
import type { GeoRun, GeoStation, GeoTrack } from "../types";
import { coordMap, placeRun } from "../lib/geo";
import { MOCK_CORRIDOR, mockCorridorRuns } from "./engine";

export const MOCK_GEO_STATIONS: GeoStation[] = [
  { station: "NDD", name: "Nidadavolu Jn", lat: 16.905, lon: 81.672, source: "mock" },
  { station: "TDD", name: "Tadepalligudem", lat: 16.813, lon: 81.527, source: "mock" },
  { station: "EE", name: "Eluru", lat: 16.716, lon: 81.104, source: "mock" },
  { station: "BZA", name: "Vijayawada Jn", lat: 16.518, lon: 80.62, source: "mock" },
  { station: "TEL", name: "Tenali Jn", lat: 16.239, lon: 80.645, source: "mock" },
  { station: "BPP", name: "Bapatla", lat: 15.904, lon: 80.467, source: "mock" },
  { station: "CLX", name: "Chirala", lat: 15.823, lon: 80.352, source: "mock" },
  { station: "OGL", name: "Ongole", lat: 15.503, lon: 80.049, source: "mock" },
];

const order = (codes: string[]) => MOCK_CORRIDOR.filter((c) => codes.includes(c.station));

export function mockGeoStations(codes: string[]): GeoStation[] {
  return MOCK_GEO_STATIONS.filter((s) => codes.includes(s.station));
}

export function mockGeoTrack(codes: string[]): GeoTrack {
  const m = coordMap(MOCK_GEO_STATIONS);
  return {
    type: "LineString",
    coordinates: order(codes)
      .map((c) => m.get(c.station))
      .filter((p): p is [number, number] => !!p),
  };
}

export function mockGeoRuns(codes: string[], at: string): GeoRun[] {
  const m = coordMap(MOCK_GEO_STATIONS);
  return mockCorridorRuns(at)
    .map((r) => placeRun(r, MOCK_CORRIDOR, m))
    .filter((r): r is GeoRun => r !== null && codes.includes(r.from_station));
}
