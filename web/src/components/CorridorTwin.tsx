import type { KeyboardEvent } from "react";
import type { CorridorStation, CrowdReport, RunSummary } from "../types";
import { CROWD_TOOLTIP } from "../types";
import { markerPaint, tierStyle, DELAY_STOPS, TIERS } from "../lib/tier";
import { formatDelay, formatIST } from "../lib/time";
import { TierGlyph } from "./bits";

interface Props {
  stations: CorridorStation[];
  runs: RunSummary[];
  serviceDate: string;
  selectedRun: string | null;
  selectedStation: string | null;
  onSelectRun: (id: string) => void;
  onSelectStation: (code: string) => void;
  /** Passenger reports (rejected ones are not drawn). */
  crowd?: CrowdReport[];
}

const CROWD_KIND: Record<string, string> = {
  stopped: "stopped",
  moving_slowly: "moving slowly",
  crowded: "very crowded",
  other: "other",
};

/** Group visible crowd reports by station; corroborated wins the marker style. */
export function crowdByStation(reports: CrowdReport[]): Map<string, { corroborated: boolean; items: CrowdReport[] }> {
  const m = new Map<string, { corroborated: boolean; items: CrowdReport[] }>();
  for (const r of reports) {
    if (r.status === "rejected") continue;
    const g = m.get(r.near_station) ?? { corroborated: false, items: [] };
    g.items.push(r);
    g.corroborated = g.corroborated || r.status === "corroborated";
    m.set(r.near_station, g);
  }
  return m;
}

const PX_PER_MIN = 6.2;
const PAD_X = 56;
const Y_DOWN = 70;
const Y_UP = 182;
const Y_STATION = 126;
const H = 250;

function activate(fn: () => void) {
  return (e: KeyboardEvent) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      fn();
    }
  };
}

export function runLabel(r: RunSummary): string {
  const where = r.to_station ? `between ${r.from_station} and ${r.to_station}` : `at ${r.from_station}`;
  return [
    `Train ${r.train_no}`,
    r.category ?? "",
    r.direction === "down" ? "down line" : "up line",
    formatDelay(r.delay_min),
    `${tierStyle(r.tier).label} data`,
    where,
    r.position_inferred ? "position estimated between reports" : "",
  ]
    .filter(Boolean)
    .join(", ");
}

/** Assign label rows so neighbouring train numbers in one lane don't overprint. */
function stagger(runs: RunSummary[], x: (p: number) => number): Map<string, number> {
  const rows = new Map<string, number>();
  const lastX: number[] = [];
  [...runs]
    .sort((a, b) => a.position - b.position)
    .forEach((r) => {
      const px = x(r.position);
      let row = 0;
      while (row < 3 && lastX[row] !== undefined && px - lastX[row] < 46) row++;
      if (row === 3) row = 0;
      lastX[row] = px;
      rows.set(r.run_id, row);
    });
  return rows;
}

export function CorridorTwin({ stations, runs, serviceDate, selectedRun, selectedStation, onSelectRun, onSelectStation, crowd = [] }: Props) {
  const crowdGroups = crowdByStation(crowd);
  if (!stations.length) return null;
  const maxOff = Math.max(...stations.map((s) => s.offset_min));
  const width = PAD_X * 2 + maxOff * PX_PER_MIN;
  const x = (p: number) => PAD_X + p * PX_PER_MIN;
  const first = stations[0].station;
  const last = stations[stations.length - 1].station;
  const down = runs.filter((r) => r.direction === "down");
  const up = runs.filter((r) => r.direction === "up");
  const rowsDown = stagger(down, x);
  const rowsUp = stagger(up, x);

  const marker = (r: RunSummary, laneY: number, row: number) => {
    const p = markerPaint(r.tier, r.delay_min);
    const cx = x(r.position);
    const sel = r.run_id === selectedRun;
    const dirSign = r.direction === "down" ? 1 : -1;
    // arrow-nosed marker pointing in the direction of travel
    const shape = `M ${-9 * dirSign} -7 L ${4 * dirSign} -7 L ${10 * dirSign} 0 L ${4 * dirSign} 7 L ${-9 * dirSign} 7 Z`;
    const labelY = laneY + (laneY === Y_DOWN ? -16 - row * 14 : 24 + row * 14);
    return (
      <g
        key={r.run_id}
        className={`train${sel ? " is-selected" : ""}`}
        transform={`translate(${cx} ${laneY})`}
        role="button"
        tabIndex={0}
        aria-label={runLabel(r)}
        aria-pressed={sel}
        onClick={() => onSelectRun(r.run_id)}
        onKeyDown={activate(() => onSelectRun(r.run_id))}
      >
        <title>
          {runLabel(r)}
          {r.next_eta ? `. Next ${r.to_station ?? ""} ETA ${formatIST(r.next_eta, serviceDate)}` : ""}
        </title>
        <rect className="hit" x={-16} y={-14} width={32} height={28} rx={6} />
        {sel && <path d={shape} className="sel-ring" transform="scale(1.5)" />}
        <path d={shape} fill={p.fill} stroke={p.stroke} strokeWidth={p.strokeWidth} strokeDasharray={p.dash} strokeLinejoin="round" />
        <text className="train-no" x={0} y={labelY - laneY} textAnchor="middle">
          {r.position_inferred ? "~" : ""}
          {r.train_no}
        </text>
      </g>
    );
  };

  return (
    <figure className="twin">
      <div className="twin-scroll" tabIndex={-1}>
        <svg
          width={width}
          height={H}
          viewBox={`0 0 ${width} ${H}`}
          role="group"
          aria-label={`Schematic of the corridor from ${first} to ${last} with ${runs.length} trains running`}
        >
          {/* lanes */}
          <line className="lane" x1={x(0)} x2={x(maxOff)} y1={Y_DOWN} y2={Y_DOWN} />
          <line className="lane" x1={x(0)} x2={x(maxOff)} y1={Y_UP} y2={Y_UP} />
          <text className="lane-label" x={x(0) - 8} y={Y_DOWN + 4} textAnchor="end" aria-hidden="true">
            Dn
          </text>
          <text className="lane-label" x={x(0) - 8} y={Y_UP + 4} textAnchor="end" aria-hidden="true">
            Up
          </text>
          <text className="lane-dir" x={x(maxOff)} y={Y_DOWN - 52} textAnchor="end" aria-hidden="true">
            Down line, towards {last} ▸
          </text>
          <text className="lane-dir" x={x(0)} y={Y_UP + 62} aria-hidden="true">
            ◂ Up line, towards {first}
          </text>

          {/* stations */}
          {stations.map((s) => {
            const sx = x(s.offset_min);
            const sel = s.station === selectedStation;
            return (
              <g
                key={s.station}
                className={`station${s.is_junction ? " is-junction" : ""}${sel ? " is-selected" : ""}`}
                role="button"
                tabIndex={0}
                aria-pressed={sel}
                aria-label={`Station ${s.station}${s.is_junction ? " junction" : ""}: open arrivals board`}
                onClick={() => onSelectStation(s.station)}
                onKeyDown={activate(() => onSelectStation(s.station))}
              >
                <line className="sleeper" x1={sx} x2={sx} y1={Y_DOWN - 9} y2={Y_UP + 9} />
                <rect className="hit" x={sx - 26} y={Y_STATION - 16} width={52} height={32} rx={6} />
                <rect className="platform" x={sx - 23} y={Y_STATION - 13} width={46} height={26} rx={s.is_junction ? 13 : 4} />
                <text className="station-code" x={sx} y={Y_STATION + 5} textAnchor="middle">
                  {s.station}
                </text>
                {s.is_junction && (
                  <text className="jn" x={sx} y={Y_STATION + 26} textAnchor="middle">
                    Jn
                  </text>
                )}
              </g>
            );
          })}

          {/* passenger reports: small pin at the platform's top-right corner */}
          {stations.map((s) => {
            const g = crowdGroups.get(s.station);
            if (!g) return null;
            const cx = x(s.offset_min) + 27;
            const cy = Y_STATION - 15;
            const label =
              `${CROWD_TOOLTIP}. ${g.items.length} report${g.items.length > 1 ? "s" : ""} near ${s.station}: ` +
              g.items
                .map((r) => `${r.run_id.split(":")[0]} ${CROWD_KIND[r.kind] ?? r.kind}, ${r.status}, ${formatIST(r.reported_at, serviceDate)}`)
                .join("; ");
            return (
              <g key={`crowd-${s.station}`} className={`crowd-pin${g.corroborated ? " is-corroborated" : ""}`} tabIndex={0} role="img" aria-label={label}>
                <title>{label}</title>
                <circle cx={cx} cy={cy} r={10} className="hit" />
                <circle cx={cx} cy={cy} r={5.5} className="crowd-dot" />
                {g.items.length > 1 && (
                  <text x={cx + 8} y={cy - 5} className="crowd-n">
                    {g.items.length}
                  </text>
                )}
              </g>
            );
          })}

          {down.map((r) => marker(r, Y_DOWN, rowsDown.get(r.run_id) ?? 0))}
          {up.map((r) => marker(r, Y_UP, rowsUp.get(r.run_id) ?? 0))}
        </svg>
      </div>
      <figcaption className="legend">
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
            <li>
              <span className="tilde" aria-hidden="true">~</span>
              <span>position estimated between reports</span>
            </li>
          </ul>
        </div>
        <div className="legend-group">
          <span className="legend-title">{CROWD_TOOLTIP}</span>
          <ul className="tier-legend">
            <li>
              <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true" className="crowd-pin">
                <circle cx="7" cy="7" r="5" className="crowd-dot" />
              </svg>
              <span>unverified</span>
            </li>
            <li>
              <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true" className="crowd-pin is-corroborated">
                <circle cx="7" cy="7" r="5" className="crowd-dot" />
              </svg>
              <span>corroborated by a second passenger</span>
            </li>
          </ul>
        </div>
      </figcaption>
    </figure>
  );
}
