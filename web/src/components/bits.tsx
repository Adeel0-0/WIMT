import { Component, type ReactNode } from "react";
import type { Tier } from "../types";
import { delayColor, markerPaint, tierStyle } from "../lib/tier";

export function TierBadge({ tier }: { tier: Tier }) {
  const s = tierStyle(tier);
  return (
    <span className={`tier-badge tier-${tier.toLowerCase()}`} title={s.meaning}>
      <TierGlyph tier={tier} delay={tier === "FRESH" || tier === "AGING" || tier === "STALE" ? 0 : null} size={10} />
      {s.label}
    </span>
  );
}

/** The twin's marker treatment, small, for legends and badges. */
export function TierGlyph({ tier, delay, size = 14 }: { tier: Tier; delay: number | null; size?: number }) {
  const p = markerPaint(tier, delay);
  const r = size / 2 - 1.5;
  return (
    <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} aria-hidden="true" className="glyph">
      <circle cx={size / 2} cy={size / 2} r={r} fill={p.fill} stroke={p.stroke} strokeWidth={Math.min(2, p.strokeWidth)} strokeDasharray={p.dash} />
    </svg>
  );
}

export function DelaySwatch({ delay }: { delay: number | null }) {
  return <span className="swatch" style={{ background: delayColor(delay) }} aria-hidden="true" />;
}

export function Chip({ kind, children }: { kind: "overdue" | "info" | "warn"; children: ReactNode }) {
  return <span className={`chip chip-${kind}`}>{children}</span>;
}

export function ErrorNote({ error, onRetry }: { error: string; onRetry?: () => void }) {
  return (
    <div className="error-note" role="alert">
      <p>{error}</p>
      {onRetry && (
        <button type="button" className="btn" onClick={onRetry}>
          Try again
        </button>
      )}
    </div>
  );
}

/** The one disclosure arrow. CSS turns it when its button or <details> is open. */
export function Chevron() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true" className="chev">
      <path d="M4 6l4 4 4-4" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

/** Keeps one broken panel from blanking the whole page. */
export class PanelBoundary extends Component<{ children: ReactNode; resetKey?: unknown }, { error: string | null; key?: unknown }> {
  state: { error: string | null; key?: unknown } = { error: null, key: this.props.resetKey };
  static getDerivedStateFromError(e: unknown) {
    return { error: e instanceof Error ? e.message : String(e) };
  }
  static getDerivedStateFromProps(p: { resetKey?: unknown }, s: { error: string | null; key?: unknown }) {
    return p.resetKey !== s.key ? { error: null, key: p.resetKey } : null;
  }
  render() {
    if (this.state.error) return <ErrorNote error={`This panel failed to render: ${this.state.error}`} />;
    return this.props.children;
  }
}
