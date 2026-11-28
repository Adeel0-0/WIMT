// Map geometry helpers (card C30). Coordinates are [lon, lat] like GeoJSON.
import type { CorridorStation, GeoRun, GeoStation, RunSummary } from "../types";

export type LonLat = [number, number];
export type Bounds = [LonLat, LonLat]; // [[minLon, minLat], [maxLon, maxLat]]

/** Bounding box of `pts`, grown by `padFrac` of its size on every side (min 0.01°). Null when empty. */
export function bounds(pts: LonLat[], padFrac = 0.08): Bounds | null {
  const ok = pts.filter((p) => Number.isFinite(p[0]) && Number.isFinite(p[1]));
  if (!ok.length) return null;
  let [w, s] = ok[0];
  let [e, n] = ok[0];
  for (const [lon, lat] of ok) {
    w = Math.min(w, lon);
    e = Math.max(e, lon);
    s = Math.min(s, lat);
    n = Math.max(n, lat);
  }
  const px = Math.max((e - w) * padFrac, 0.01);
  const py = Math.max((n - s) * padFrac, 0.01);
  return [
    [w - px, s - py],
    [e + px, n + py],
  ];
}

/** Linear interpolation between two points (f clamped to 0..1). */
export function interpolate(a: LonLat, b: LonLat, f: number): LonLat {
  const t = Math.min(1, Math.max(0, Number.isFinite(f) ? f : 0));
  return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t];
}

/** Initial great-circle bearing a -> b in degrees, 0 = north, clockwise; null for the same point. */
export function bearing(a: LonLat, b: LonLat): number | null {
  if (a[0] === b[0] && a[1] === b[1]) return null;
  const toR = Math.PI / 180;
  const [l1, p1] = [a[0] * toR, a[1] * toR];
  const [l2, p2] = [b[0] * toR, b[1] * toR];
  const y = Math.sin(l2 - l1) * Math.cos(p2);
  const x = Math.cos(p1) * Math.sin(p2) - Math.sin(p1) * Math.cos(p2) * Math.cos(l2 - l1);
  return ((Math.atan2(y, x) * 180) / Math.PI + 360) % 360;
}

/**
 * Place a corridor run on the map the way the contract describes GeoRun: interpolate between the
 * coordinates of `from_station` and `to_station` with the same fraction as the schematic position.
 * Used by the mock API and by the client when only RunSummary is available. Null when a station
 * has no coordinates.
 */
export function placeRun(run: RunSummary, layout: CorridorStation[], coords: Map<string, LonLat>): GeoRun | null {
  const a = coords.get(run.from_station);
  if (!a) return null;
  const offA = layout.find((s) => s.station === run.from_station)?.offset_min;
  const to = run.to_station;
  const b = to ? coords.get(to) : undefined;
  const offB = to ? layout.find((s) => s.station === to)?.offset_min : undefined;
  let p: LonLat = a;
  let brg: number | null = null;
  if (to && b && offA !== undefined && offB !== undefined && offA !== offB) {
    p = interpolate(a, b, (run.position - offA) / (offB - offA));
    brg = bearing(a, b);
  }
  return { ...run, lon: p[0], lat: p[1], bearing_deg: brg };
}

export function coordMap(stations: GeoStation[]): Map<string, LonLat> {
  return new Map(stations.map((s) => [s.station, [s.lon, s.lat] as LonLat]));
}

/**
 * Equirectangular projection into a `w` x `h` box (with cos(lat) correction) for the offline SVG
 * fallback. Keeps aspect ratio and centres the bounds.
 */
export function projector(b: Bounds, w: number, h: number): (p: LonLat) => [number, number] {
  const [[w0, s0], [e0, n0]] = b;
  const k = Math.cos((((s0 + n0) / 2) * Math.PI) / 180);
  const spanX = Math.max((e0 - w0) * k, 1e-9);
  const spanY = Math.max(n0 - s0, 1e-9);
  const scale = Math.min(w / spanX, h / spanY);
  const ox = (w - spanX * scale) / 2;
  const oy = (h - spanY * scale) / 2;
  return ([lon, lat]) => [ox + (lon - w0) * k * scale, oy + (n0 - lat) * scale];
}
