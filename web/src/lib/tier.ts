import type { Tier } from "../types";

export interface TierStyle {
  tier: Tier;
  label: string;
  /** What a rider should understand from this tier. */
  meaning: string;
  /** Marker treatment on the twin. */
  fill: "delay" | "none" | "grey";
  stroke: "delay" | "grey";
  dash: string | undefined;
  /** Whether an ETA is expected to exist at this tier. */
  hasEta: boolean;
}

const STYLES: Record<Tier, TierStyle> = {
  FRESH: {
    tier: "FRESH",
    label: "Fresh",
    meaning: "Reported in the last 15 min. Model ETA with its 80% window.",
    fill: "delay",
    stroke: "delay",
    dash: undefined,
    hasEta: true,
  },
  AGING: {
    tier: "AGING",
    label: "Aging",
    meaning: "Last report 15–45 min old. Model ETA, wider window.",
    fill: "none",
    stroke: "delay",
    dash: undefined,
    hasEta: true,
  },
  STALE: {
    tier: "STALE",
    label: "Stale",
    meaning: "Last report 45–60 min old. Widest window; check where it was last seen.",
    fill: "none",
    stroke: "delay",
    dash: "3 2",
    hasEta: true,
  },
  DARK: {
    tier: "DARK",
    label: "Dark",
    meaning: "No report for over an hour. No ETA: schedule and last verified event only.",
    fill: "grey",
    stroke: "grey",
    dash: undefined,
    hasEta: false,
  },
  EXCEPTION: {
    tier: "EXCEPTION",
    label: "Cancelled or diverted",
    meaning: "The run was cancelled or diverted. No ETA.",
    fill: "grey",
    stroke: "grey",
    dash: "1 2",
    hasEta: false,
  },
};

export const TIERS: Tier[] = ["FRESH", "AGING", "STALE", "DARK", "EXCEPTION"];

export function tierStyle(tier: Tier): TierStyle {
  return STYLES[tier] ?? STYLES.DARK;
}

/** Delay buckets for the sequential scale (minutes late). Lighter = closer to time. */
export const DELAY_STOPS: { max: number; label: string; varName: string }[] = [
  { max: 5, label: "≤ 5", varName: "--delay-0" },
  { max: 15, label: "5–15", varName: "--delay-1" },
  { max: 30, label: "15–30", varName: "--delay-2" },
  { max: 60, label: "30–60", varName: "--delay-3" },
  { max: Infinity, label: "> 60", varName: "--delay-4" },
];

/** CSS colour (var reference) for a delay, on a sequential scale; grey when unknown. */
export function delayColor(delay: number | null | undefined): string {
  if (delay === null || delay === undefined || Number.isNaN(delay)) return "var(--grey-marker)";
  const d = Math.max(0, delay);
  const stop = DELAY_STOPS.find((s) => d <= s.max) ?? DELAY_STOPS[DELAY_STOPS.length - 1];
  return `var(${stop.varName})`;
}

/** Resolved fill/stroke/dash for a twin marker. */
export function markerPaint(tier: Tier, delay: number | null | undefined) {
  const s = tierStyle(tier);
  const c = delayColor(delay);
  return {
    fill: s.fill === "delay" ? c : s.fill === "grey" ? "var(--grey-marker)" : "var(--surface)",
    stroke: s.stroke === "delay" ? c : "var(--grey-marker-edge)",
    dash: s.dash,
    strokeWidth: s.fill === "none" ? 2.5 : 1.5,
  };
}
