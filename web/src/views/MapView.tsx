// Map view (card C30): MapLibre GL over OSM raster tiles, with the corridor track, station dots and
// train markers placed by the geo routes (C31). Train markers use the schematic's delay colour scale
// and freshness styling. If tiles fail (offline, blocked) the map keeps a plain background; if WebGL
// is unavailable an SVG drawing of the same geometry is shown instead.
import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { createPortal } from "react-dom";
import maplibregl from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
import type { GeoRun, GeoStation, ReplayInfo } from "../types";
import { useApi, useLoad } from "../hooks";
import { useRider } from "../rider";
import { bounds, coordMap, projector, type Bounds, type LonLat } from "../lib/geo";
import { DELAY_STOPS, TIERS, markerPaint, tierStyle } from "../lib/tier";
import { formatIST, istDate } from "../lib/time";
import { runLabel } from "../components/CorridorTwin";
import { ErrorNote, PanelBoundary, TierGlyph } from "../components/bits";
import { RunPanel } from "../components/RunPanel";
import { StationBoard } from "../components/StationBoard";
import type { Detail } from "./CorridorView";
import { useMode } from "../mode";

const OSM_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
const TILE_URL: string = (import.meta.env.VITE_TILE_URL as string | undefined) || OSM_URL;
const TILE_ATTRIBUTION =
  (import.meta.env.VITE_TILE_ATTRIBUTION as string | undefined) ||
  '© <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">OpenStreetMap contributors</a>';
const TILE_FAILS_BEFORE_FALLBACK = 3;

interface Props {
  info: ReplayInfo;
  version: number;
  runVersions: Record<string, number>;
  detail: Detail;
  onDetail: (d: Detail) => void;
}

function cssVar(name: string, fallback: string): string {
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return v || fallback;
}

const isDark = () => cssVar("color-scheme", "light").includes("dark");

function activate(fn: () => void) {
  return (e: KeyboardEvent) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      fn();
    }
  };
}

/** Arrow-nosed marker (same shape as the schematic), pointing east; rotated by bearing. */
const SHAPE = "M -9 -7 L 4 -7 L 10 0 L 4 7 L -9 7 Z";

function TrainGlyph({ run, selected }: { run: GeoRun; selected: boolean }) {
  const p = markerPaint(run.tier, run.delay_min);
  const rot = run.bearing_deg == null ? (run.direction === "down" ? 0 : 180) : run.bearing_deg - 90;
  return (
    <svg width="30" height="30" viewBox="-15 -15 30 30" aria-hidden="true" className="geo-train-svg">
      <g transform={`rotate(${rot})`}>
        {selected && <path d={SHAPE} className="sel-ring" transform="scale(1.45)" />}
        <path d={SHAPE} fill={p.fill} stroke={p.stroke} strokeWidth={p.strokeWidth} strokeDasharray={p.dash} strokeLinejoin="round" />
      </g>
    </svg>
  );
}

function TrainMarker({ run, selected, serviceDate, onSelect }: { run: GeoRun; selected: boolean; serviceDate: string; onSelect: () => void }) {
  const eta = run.next_eta ? `. Next ${run.to_station ?? ""} ETA ${formatIST(run.next_eta, serviceDate)}` : "";
  return (
    <button
      type="button"
      className={`geo-train${selected ? " is-selected" : ""}`}
      aria-label={runLabel(run) + eta}
      aria-pressed={selected}
      title={runLabel(run) + eta}
      onClick={onSelect}
    >
      <TrainGlyph run={run} selected={selected} />
      <span className="geo-train-no">
        {run.position_inferred ? "~" : ""}
        {run.train_no}
      </span>
    </button>
  );
}

function StationMarker({ st, selected, junction, onSelect }: { st: GeoStation; selected: boolean; junction: boolean; onSelect: () => void }) {
  return (
    <button
      type="button"
      className={`geo-station${selected ? " is-selected" : ""}${junction ? " is-junction" : ""}`}
      aria-label={`Station ${st.station}${st.name ? ` (${st.name})` : ""}: open arrivals board`}
      aria-pressed={selected}
      title={st.name ? `${st.station} · ${st.name}` : st.station}
      onClick={onSelect}
    >
      <span className="geo-station-dot" aria-hidden="true" />
      <span className="geo-station-code">{st.station}</span>
    </button>
  );
}

/** Get-or-create a detached element per key, for markers rendered through portals. */
function useElements() {
  const ref = useRef(new Map<string, HTMLElement>());
  return (key: string, cls: string) => {
    let el = ref.current.get(key);
    if (!el) {
      el = document.createElement("div");
      el.className = cls;
      ref.current.set(key, el);
    }
    return el;
  };
}

interface GLProps {
  stations: GeoStation[];
  track: LonLat[];
  runs: GeoRun[];
  box: Bounds;
  junctions: Set<string>;
  detail: Detail;
  serviceDate: string;
  onDetail: (d: Detail) => void;
  onGlFail: () => void;
}

function GLMap({ stations, track, runs, box, junctions, detail, serviceDate, onDetail, onGlFail }: GLProps) {
  const holder = useRef<HTMLDivElement>(null);
  const mapRef = useRef<maplibregl.Map | null>(null);
  const markers = useRef(new Map<string, maplibregl.Marker>());
  const [ready, setReady] = useState(false);
  const [tilesOk, setTilesOk] = useState(() => (typeof navigator === "undefined" ? true : navigator.onLine !== false));
  const el = useElements();
  const boxRef = useRef(box);
  boxRef.current = box;

  // create the map once
  useEffect(() => {
    if (!holder.current) return;
    let map: maplibregl.Map;
    let fails = 0;
    const startTiles = typeof navigator === "undefined" || navigator.onLine !== false;
    try {
      map = new maplibregl.Map({
        container: holder.current,
        style: {
          version: 8,
          sources: {
            tiles: { type: "raster", tiles: [TILE_URL], tileSize: 256, maxzoom: 18, attribution: TILE_ATTRIBUTION },
          },
          layers: [
            { id: "bg", type: "background", paint: { "background-color": cssVar("--surface-2", "#dde4e8") } },
            {
              id: "tiles",
              type: "raster",
              source: "tiles",
              layout: { visibility: startTiles ? "visible" : "none" },
              paint: {
                "raster-opacity": 0.75,
                "raster-saturation": -0.7,
                "raster-brightness-max": isDark() ? 0.55 : 1,
                "raster-fade-duration": 0,
              },
            },
          ],
        },
        bounds: boxRef.current as [LonLat, LonLat],
        fitBoundsOptions: { padding: 32 },
        minZoom: 5,
        maxZoom: 13, // keeps tile requests low: corridor-scale only
        attributionControl: { compact: true },
        dragRotate: false,
        // the map sits inside a scrolling page: wheel scrolls the page, Ctrl/Cmd + wheel zooms
        cooperativeGestures: true,
        pitchWithRotate: false,
        refreshExpiredTiles: false,
        fadeDuration: 0,
      });
    } catch {
      onGlFail();
      return;
    }
    map.touchZoomRotate.disableRotation();
    map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
    map.on("error", (e) => {
      const ev = e as unknown as { sourceId?: string; tile?: unknown };
      if (ev.sourceId === "tiles" || ev.tile) {
        fails++;
        if (fails >= TILE_FAILS_BEFORE_FALLBACK && map.getLayer("tiles")) {
          map.setLayoutProperty("tiles", "visibility", "none");
          setTilesOk(false);
        }
      }
    });
    map.on("load", () => {
      map.addSource("track", { type: "geojson", data: { type: "Feature", properties: {}, geometry: { type: "LineString", coordinates: [] } } });
      map.addLayer({
        id: "track-casing",
        type: "line",
        source: "track",
        layout: { "line-cap": "round", "line-join": "round" },
        paint: { "line-color": cssVar("--surface", "#f6f8f9"), "line-width": 7 },
      });
      map.addLayer({
        id: "track",
        type: "line",
        source: "track",
        layout: { "line-cap": "round", "line-join": "round" },
        paint: { "line-color": cssVar("--track", "#2b3c49"), "line-width": 3.5 },
      });
      setReady(true);
    });
    mapRef.current = map;
    // follow the theme (data-theme attribute or system scheme)
    const recolour = () => {
      if (!map.getLayer("bg")) return;
      map.setPaintProperty("bg", "background-color", cssVar("--surface-2", "#dde4e8"));
      if (map.getLayer("tiles")) map.setPaintProperty("tiles", "raster-brightness-max", isDark() ? 0.55 : 1);
      if (map.getLayer("track")) {
        map.setPaintProperty("track", "line-color", cssVar("--track", "#2b3c49"));
        map.setPaintProperty("track-casing", "line-color", cssVar("--surface", "#f6f8f9"));
      }
    };
    const mo = new MutationObserver(recolour);
    mo.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    const mq = window.matchMedia?.("(prefers-color-scheme: dark)");
    mq?.addEventListener?.("change", recolour);
    const offline = () => {
      if (map.getLayer("tiles")) map.setLayoutProperty("tiles", "visibility", "none");
      setTilesOk(false);
    };
    window.addEventListener("offline", offline);
    const all = markers.current;
    return () => {
      mo.disconnect();
      mq?.removeEventListener?.("change", recolour);
      window.removeEventListener("offline", offline);
      all.forEach((m) => m.remove());
      all.clear();
      map.remove();
      mapRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // track geometry
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !ready) return;
    const src = map.getSource("track") as maplibregl.GeoJSONSource | undefined;
    src?.setData({ type: "Feature", properties: {}, geometry: { type: "LineString", coordinates: track } });
  }, [ready, track]);

  // fit to the corridor when its bounds change
  const boxKey = box.flat().join(",");
  useEffect(() => {
    mapRef.current?.fitBounds(box as [LonLat, LonLat], { padding: 32, animate: false });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [boxKey]);

  // sync HTML markers with stations + runs
  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;
    const want = new Map<string, { at: LonLat; cls: string }>();
    stations.forEach((s) => want.set(`st:${s.station}`, { at: [s.lon, s.lat], cls: "geo-marker geo-marker-station" }));
    runs.forEach((r) => want.set(`run:${r.run_id}`, { at: [r.lon, r.lat], cls: "geo-marker geo-marker-train" }));
    markers.current.forEach((m, k) => {
      if (!want.has(k)) {
        m.remove();
        markers.current.delete(k);
      }
    });
    want.forEach((w, k) => {
      const existing = markers.current.get(k);
      if (existing) existing.setLngLat(w.at);
      else markers.current.set(k, new maplibregl.Marker({ element: el(k, w.cls), anchor: "center" }).setLngLat(w.at).addTo(map));
    });
  });

  const selRun = detail?.kind === "run" ? detail.id : null;
  const selSt = detail?.kind === "station" ? detail.code : null;
  return (
    <>
      <div ref={holder} className="geo-map" />
      <button type="button" className="btn geo-fit" onClick={() => mapRef.current?.fitBounds(box as [LonLat, LonLat], { padding: 32 })}>
        Fit corridor
      </button>
      {!tilesOk && (
        <p className="geo-note" role="status">
          Map tiles are unavailable, so stations and trains are drawn on a plain background.
        </p>
      )}
      {stations.map((s) =>
        createPortal(
          <StationMarker
            st={s}
            selected={s.station === selSt}
            junction={junctions.has(s.station)}
            onSelect={() => onDetail({ kind: "station", code: s.station })}
          />,
          el(`st:${s.station}`, "geo-marker geo-marker-station"),
          `st:${s.station}`,
        ),
      )}
      {runs.map((r) =>
        createPortal(
          <TrainMarker run={r} selected={r.run_id === selRun} serviceDate={serviceDate} onSelect={() => onDetail({ kind: "run", id: r.run_id })} />,
          el(`run:${r.run_id}`, "geo-marker geo-marker-train"),
          `run:${r.run_id}`,
        ),
      )}
    </>
  );
}

/** No WebGL: the same geometry as an SVG drawing (equirectangular, no tiles). */
function SvgMap({ stations, track, runs, box, junctions, detail, serviceDate, onDetail }: Omit<GLProps, "onGlFail">) {
  const W = 900;
  const H = 520;
  const proj = projector(box, W, H);
  const line = track.map((p) => proj(p).join(",")).join(" ");
  const selRun = detail?.kind === "run" ? detail.id : null;
  const selSt = detail?.kind === "station" ? detail.code : null;
  return (
    <svg className="geo-svg" viewBox={`0 0 ${W} ${H}`} role="group" aria-label={`Map of the corridor with ${runs.length} trains (drawing without map tiles)`}>
      <polyline points={line} className="geo-svg-casing" />
      <polyline points={line} className="geo-svg-track" />
      {stations.map((s) => {
        const [x, y] = proj([s.lon, s.lat]);
        return (
          <g
            key={s.station}
            className={`station geo-svg-station${s.station === selSt ? " is-selected" : ""}${junctions.has(s.station) ? " is-junction" : ""}`}
            role="button"
            tabIndex={0}
            aria-pressed={s.station === selSt}
            aria-label={`Station ${s.station}: open arrivals board`}
            onClick={() => onDetail({ kind: "station", code: s.station })}
            onKeyDown={activate(() => onDetail({ kind: "station", code: s.station }))}
          >
            <circle cx={x} cy={y} r={14} className="hit" />
            <circle cx={x} cy={y} r={junctions.has(s.station) ? 7 : 5.5} className="geo-svg-dot" />
            <text x={x + 11} y={y + 4} className="station-code">
              {s.station}
            </text>
          </g>
        );
      })}
      {runs.map((r) => {
        const [x, y] = proj([r.lon, r.lat]);
        const p = markerPaint(r.tier, r.delay_min);
        const rot = r.bearing_deg == null ? (r.direction === "down" ? 0 : 180) : r.bearing_deg - 90;
        const sel = r.run_id === selRun;
        return (
          <g
            key={r.run_id}
            className={`train${sel ? " is-selected" : ""}`}
            transform={`translate(${x} ${y})`}
            role="button"
            tabIndex={0}
            aria-pressed={sel}
            aria-label={runLabel(r)}
            onClick={() => onDetail({ kind: "run", id: r.run_id })}
            onKeyDown={activate(() => onDetail({ kind: "run", id: r.run_id }))}
          >
            <title>{`${runLabel(r)}${r.next_eta ? `. Next ${r.to_station ?? ""} ETA ${formatIST(r.next_eta, serviceDate)}` : ""}`}</title>
            <rect className="hit" x={-16} y={-14} width={32} height={28} rx={6} />
            <g transform={`rotate(${rot})`}>
              {sel && <path d={SHAPE} className="sel-ring" transform="scale(1.5)" />}
              <path d={SHAPE} fill={p.fill} stroke={p.stroke} strokeWidth={p.strokeWidth} strokeDasharray={p.dash} strokeLinejoin="round" />
            </g>
            <text className="train-no" y={-14} textAnchor="middle">
              {r.position_inferred ? "~" : ""}
              {r.train_no}
            </text>
          </g>
        );
      })}
    </svg>
  );
}

function MapLegend() {
  const { live } = useMode();
  return (
    <div className="legend geo-legend">
      <div className="legend-group" aria-label="Colour shows delay">
        <span className="legend-title">Delay, min late</span>
        <span className="delay-scale">
          {DELAY_STOPS.map((d) => (
            <span key={d.label} className="delay-step">
              <span className="swatch" style={{ background: `var(${d.varName})` }} aria-hidden="true" />
              {d.label}
            </span>
          ))}
        </span>
      </div>
      <div className="legend-group">
        <span className="legend-title">Marker shows how recent the last report is</span>
        <ul className="tier-legend">
          {TIERS.filter((t) => t !== "EXCEPTION").map((t) => (
            <li key={t} title={tierStyle(t).meaning}>
              <TierGlyph tier={t} delay={t === "DARK" ? null : 20} />
              <span>
                <b>{tierStyle(t).label}</b> {t === "FRESH" ? "solid" : t === "AGING" ? "outlined" : t === "STALE" ? "dashed" : "grey, no ETA"}
              </span>
            </li>
          ))}
        </ul>
      </div>
      <div className="legend-group">
        <span className="legend-title">Where the lines come from</span>
        <ul className="tier-legend">
          <li>
            <span className="tilde" aria-hidden="true">~</span>
            <span>{live ? "positions estimated between reports" : "positions estimated between reports, not GPS"}</span>
          </li>
          <li>
            <span className="geo-legend-line" aria-hidden="true" />
            <span>track drawn as straight lines between stations</span>
          </li>
          <li>
            <span>Station locations: datameet (CC0)</span>
          </li>
        </ul>
      </div>
    </div>
  );
}

export default function MapView({ info, version, runVersions, detail, onDetail }: Props) {
  const api = useApi();
  const rider = useRider();
  const codes = info.corridor.map((c) => c.station);
  const key = codes.join(",");
  const atT = rider.at;
  const serviceDate = istDate(atT);
  const geoStations = useLoad((s) => api.geoStations(codes, s), [api, key]);
  const geoTrack = useLoad((s) => api.geoTrack(codes, s), [api, key]);
  const geoRuns = useLoad((s) => api.geoRuns(codes, atT, s), [api, key, atT, version]);
  const [glFailed, setGlFailed] = useState(false);

  const stations = useMemo(() => geoStations.data ?? [], [geoStations.data]);
  const track = useMemo<LonLat[]>(() => {
    const t = geoTrack.data?.coordinates ?? [];
    if (t.length >= 2) return t;
    // no track from the server: join the stations in corridor order
    const m = coordMap(stations);
    return codes.map((c) => m.get(c)).filter((p): p is LonLat => !!p);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [geoTrack.data, stations, key]);
  const box = useMemo(() => bounds([...stations.map((s) => [s.lon, s.lat] as LonLat), ...track]), [stations, track]);
  const junctions = useMemo(() => new Set(rider.stations.filter((s) => s.is_junction).map((s) => s.station)), [rider.stations]);
  const runs = geoRuns.data ?? [];
  const missing = codes.filter((c) => geoStations.data && !stations.some((s) => s.station === c));

  return (
    <div className="explore-grid">
      <section className="twin-wrap geo-wrap" aria-labelledby="map-h">
        <div className="twin-head">
          <h1 id="map-h">Vijayawada corridor map</h1>
          <p className="muted">
            {runs.length} trains placed on the map. Positions are estimated between reports. Select a train for its stops, or a station
            for its arrivals.
          </p>
        </div>
        {geoStations.error && <ErrorNote error={`Could not load station locations: ${geoStations.error}`} />}
        {geoRuns.error && <ErrorNote error={`Could not load trains: ${geoRuns.error}`} />}
        {missing.length > 0 && (
          <p className="geo-note">No coordinates for {missing.join(", ")}; trains next to those stations are not drawn.</p>
        )}
        <div className="geo-frame">
          {box && !glFailed && (
            <GLMap
              stations={stations}
              track={track}
              runs={runs}
              box={box}
              junctions={junctions}
              detail={detail}
              serviceDate={serviceDate}
              onDetail={onDetail}
              onGlFail={() => setGlFailed(true)}
            />
          )}
          {box && glFailed && (
            <SvgMap stations={stations} track={track} runs={runs} box={box} junctions={junctions} detail={detail} serviceDate={serviceDate} onDetail={onDetail} />
          )}
          {!box && !geoStations.error && <p className="muted loading">Loading station locations…</p>}
        </div>
        <MapLegend />
      </section>

      <div className="detail geo-detail">
        <PanelBoundary resetKey={detail ? JSON.stringify(detail) : null}>
          {detail?.kind === "run" && (
            <RunPanel
              runId={detail.id}
              at={atT}
              runVersion={runVersions[detail.id] ?? 0}
              summary={runs.find((r) => r.run_id === detail.id) ?? null}
              onClose={() => onDetail(null)}
            />
          )}
          {detail?.kind === "station" && (
            <StationBoard
              key={detail.code}
              station={rider.stations.find((s) => s.station === detail.code) ?? { station: detail.code, offset_min: 0 }}
              at={atT}
              version={version}
              serviceDate={serviceDate}
              onSelectRun={(id) => onDetail({ kind: "run", id })}
              onClose={() => onDetail(null)}
            />
          )}
          {!detail && (
            <div className="panel empty">
              <h2>Nothing selected</h2>
              <p className="muted">Pick a train on the map for its stops and ETAs, or a station for its arrivals board.</p>
            </div>
          )}
        </PanelBoundary>
      </div>
    </div>
  );
}
