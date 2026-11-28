import { useEffect, useState } from "react";
import type { ConnState } from "../lib/stream";
import type { ModeInfo } from "../types";
import { formatClock } from "../lib/time";
import { BUDGET_EXHAUSTED_TEXT, NO_KEY_TEXT, clockAnnouncement } from "../lib/live";
import { ConnDot, shortDay } from "./ReplayBar";

interface Props {
  mode: ModeInfo;
  /** Server time minus browser time (ms), from /mode `now`, so the clock shows the server's IST. */
  skewMs: number;
  conn: ConnState;
  mock: boolean;
  /** Initial clock value (tests); defaults to the browser clock + skew. */
  nowMs?: number;
}

/**
 * Ticking IST clock. The seconds are visual only (aria-hidden); a polite live region carries
 * "HH:MM IST", whose text changes only on a minute change, so screen readers are not told every second.
 */
export function LiveClock({ skewMs, nowMs }: { skewMs: number; nowMs?: number }) {
  const [now, setNow] = useState(() => nowMs ?? Date.now() + skewMs);
  useEffect(() => {
    let id: ReturnType<typeof setTimeout>;
    const tick = () => {
      const t = Date.now() + skewMs;
      setNow(t);
      id = setTimeout(tick, 1000 - (t % 1000) + 5);
    };
    tick();
    return () => clearTimeout(id);
  }, [skewMs]);
  const iso = new Date(now).toISOString();
  return (
    <span className="clock live-clock">
      <time dateTime={iso} aria-hidden="true">
        {formatClock(iso)}
      </time>
      <span className="sr-only" aria-live="polite" aria-atomic="true" data-testid="clock-announce">
        {clockAnnouncement(iso)}
      </span>
    </span>
  );
}

/** LIVE strip: a tag, today and the clock. Nothing to set; a single line appears only when something is wrong. */
export function LiveBar({ mode, skewMs, conn, nowMs }: Props) {
  const today = new Date(nowMs ?? Date.now() + skewMs).toISOString();
  const exhausted = !!mode.budget?.exhausted;
  const problem = !mode.key_configured ? NO_KEY_TEXT : exhausted ? `${BUDGET_EXHAUSTED_TEXT}.` : null;

  return (
    <section className="sbar is-live" aria-label="Live status">
      <span className="sbar-tag live-tag">
        <span className="live-dot" aria-hidden="true" />
        Live
      </span>
      <span className="sbar-day">{shortDay(today)}</span>
      <LiveClock skewMs={skewMs} nowMs={nowMs} />
      <ConnDot conn={conn} />
      {mode.replay_url && (
        <a className="sbar-link" href={mode.replay_url}>
          Past days
        </a>
      )}
      {problem && (
        <p className="sbar-problem" role="status">
          {problem}
        </p>
      )}
    </section>
  );
}
