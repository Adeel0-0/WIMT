// Connection (transfer) presentation logic: label styling, the probability sentence and the
// timeline-strip geometry. Pure functions so they can be unit-tested in node.
import type { ConnLabel, ConnectionView } from "../types";
import { toMs } from "./time";

export interface ConnStyle {
  label: ConnLabel;
  /** Big word shown to the rider. */
  text: string;
  /** CSS modifier: conn-ok / conn-tight / conn-risk / conn-missed / conn-unknown. */
  tone: "ok" | "tight" | "risk" | "missed" | "unknown";
  /** Non-colour cue drawn next to the word. */
  glyph: string;
  /** What the label means in rider terms. */
  meaning: string;
}

const STYLES: Record<ConnLabel, ConnStyle> = {
  comfortable: {
    label: "comfortable",
    text: "Comfortable",
    tone: "ok",
    glyph: "✓",
    meaning: "Even with the inbound late at the end of its window, there is slack after the walk.",
  },
  tight: {
    label: "tight",
    text: "Tight",
    tone: "tight",
    glyph: "≈",
    meaning: "It can work in the worst case, but only just. Be at the door before arrival.",
  },
  at_risk: {
    label: "at_risk",
    text: "At risk",
    tone: "risk",
    glyph: "!",
    meaning: "The worst case misses. Look at the backups now.",
  },
  missed: {
    label: "missed",
    text: "Missed",
    tone: "missed",
    glyph: "✕",
    meaning: "Even the best case leaves no time to make it. Use a backup.",
  },
  unknown: {
    label: "unknown",
    text: "Unknown",
    tone: "unknown",
    glyph: "?",
    meaning: "One of the trains has no usable estimate right now, so the margin cannot be worked out.",
  },
};

export function connectionStyle(label: ConnLabel | string | null | undefined): ConnStyle {
  return STYLES[(label ?? "unknown") as ConnLabel] ?? STYLES.unknown;
}

export const MARGINS_ONLY = "Margins only — not a probability";

/**
 * The only place a percentage may appear: paired history (same station, same two trains,
 * past days) with its count. Anything else gets the margins-only sentence.
 */
export function probabilityText(v: Pick<ConnectionView, "basis" | "paired_success_rate" | "paired_n">): string {
  if (
    v.basis === "paired_history" &&
    typeof v.paired_n === "number" &&
    v.paired_n > 0 &&
    typeof v.paired_success_rate === "number" &&
    Number.isFinite(v.paired_success_rate)
  ) {
    const pct = Math.round(Math.max(0, Math.min(1, v.paired_success_rate)) * 100);
    return `Based on ${v.paired_n} past day${v.paired_n === 1 ? "" : "s"}: ${pct}% made it`;
  }
  return MARGINS_ONLY;
}

/** "+12 min", "−4 min", "—". */
export function marginText(m: number | null | undefined): string {
  if (m === null || m === undefined || Number.isNaN(m)) return "—";
  const r = Math.round(m);
  return `${r > 0 ? "+" : r < 0 ? "−" : ""}${Math.abs(r)} min`;
}

export interface Span {
  x0: number;
  x1: number;
  t0: number;
  t1: number;
}

export interface TimelineGeom {
  width: number;
  domain: [number, number];
  /** Inbound arrival window (lo..hi). */
  inbound: Span;
  /** Walk + boarding buffer, drawn from the LATE end of the inbound window (worst case). */
  walk: Span;
  /** Outbound departure window (lo..hi). */
  outbound: Span;
  /** Scheduled outbound departure, if known. */
  schedX: number | null;
  /** Worst-case gap between walk end and the early outbound bound; negative = overlap. */
  gap: Span & { positive: boolean };
  ticks: { x: number; t: number }[];
}

const MIN = 60_000;

/**
 * Lay the transfer out on one time axis of `width` px (with `pad` px each side). Returns null
 * when either train lacks the times needed to draw it.
 */
export function connectionTimeline(v: ConnectionView, width: number, pad = 12): TimelineGeom | null {
  const inLo = toMs(v.inbound?.window?.lo ?? v.inbound?.eta ?? null);
  const inHi = toMs(v.inbound?.window?.hi ?? v.inbound?.eta ?? null);
  const outLo = toMs(v.outbound_dep_lo ?? v.outbound_sched_dep);
  const outHi = toMs(v.outbound_dep_hi ?? v.outbound_sched_dep);
  if (inLo === null || inHi === null || outLo === null || outHi === null) return null;
  const walkEnd = inHi + v.walk_min * MIN;
  const sched = toMs(v.outbound_sched_dep);
  const times = [inLo, inHi, walkEnd, outLo, outHi, ...(sched !== null ? [sched] : [])];
  // 5 min of air on both sides, snapped to 5-minute marks.
  const step5 = 5 * MIN;
  const d0 = Math.floor((Math.min(...times) - step5) / step5) * step5;
  const d1 = Math.ceil((Math.max(...times) + step5) / step5) * step5;
  const inner = Math.max(1, width - 2 * pad);
  const x = (t: number) => pad + ((t - d0) / (d1 - d0)) * inner;
  const span = (t0: number, t1: number): Span => ({ t0, t1, x0: x(t0), x1: x(t1) });

  const totalMin = (d1 - d0) / MIN;
  const tickMin = totalMin <= 40 ? 5 : totalMin <= 90 ? 10 : totalMin <= 180 ? 15 : 30;
  const ticks: { x: number; t: number }[] = [];
  for (let t = Math.ceil(d0 / (tickMin * MIN)) * tickMin * MIN; t <= d1; t += tickMin * MIN) ticks.push({ x: x(t), t });

  const gapA = Math.min(walkEnd, outLo);
  const gapB = Math.max(walkEnd, outLo);
  return {
    width,
    domain: [d0, d1],
    inbound: span(inLo, inHi),
    walk: span(inHi, walkEnd),
    outbound: span(outLo, outHi),
    schedX: sched !== null ? x(sched) : null,
    gap: { ...span(gapA, gapB), positive: outLo >= walkEnd },
    ticks,
  };
}
