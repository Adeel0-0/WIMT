import { useEffect, useId, useRef, useState } from "react";
import type { ConnState } from "../lib/stream";
import type { ModeInfo } from "../types";
import { formatClock, formatLongDate } from "../lib/time";
import { BUDGET_EXHAUSTED_TEXT, NO_KEY_TEXT, budgetText, clockAnnouncement, sourceLabel } from "../lib/live";

interface Props {
  mode: ModeInfo;
  /** Server time minus browser time (ms), from /mode `now`, so the clock shows the server's IST. */
  skewMs: number;
  conn: ConnState;
  mock: boolean;
  /** Initial clock value (tests); defaults to the browser clock + skew. */
  nowMs?: number;
}

const CONN_TEXT: Record<ConnState, string> = {
  idle: "Live updates not connected",
  connecting: "Connecting to live updates",
  open: "Live updates connected",
  reconnecting: "Live updates lost, reconnecting",
  closed: "Live updates closed",
};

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
      </time>{" "}
      <abbr title="India Standard Time" aria-hidden="true">
        IST
      </abbr>
      <span className="sr-only" aria-live="polite" aria-atomic="true" data-testid="clock-announce">
        {clockAnnouncement(iso)}
      </span>
    </span>
  );
}

/** Status strip for LIVE mode: no speed, pause, day picker or time slider (the server rejects seeking). */
export function LiveBar({ mode, skewMs, conn, mock, nowMs }: Props) {
  const [open, setOpen] = useState(false);
  const uid = useId();
  const btnRef = useRef<HTMLButtonElement>(null);
  const popRef = useRef<HTMLDivElement>(null);
  const today = new Date(nowMs ?? Date.now() + skewMs).toISOString();
  const source = sourceLabel(mode.source);
  const b = mode.budget;
  const exhausted = !!b?.exhausted;

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setOpen(false);
        btnRef.current?.focus();
      }
    };
    const onDown = (e: MouseEvent) => {
      const t = e.target as Node;
      if (!popRef.current?.contains(t) && !btnRef.current?.contains(t)) setOpen(false);
    };
    document.addEventListener("keydown", onKey);
    document.addEventListener("mousedown", onDown);
    return () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("mousedown", onDown);
    };
  }, [open]);

  return (
    <section className="replay live" aria-label="Live status">
      <div className="replay-row">
        <p className="replay-status">
          <span className="live-tag" title="Today's trains in real time">
            <span className="live-dot" aria-hidden="true" />
            Live
          </span>
          <span className="replay-date">{formatLongDate(today)}</span>
          <LiveClock skewMs={skewMs} nowMs={nowMs} />
          <span className="live-source muted small">Source: {mock ? `${source} (sample)` : source}</span>
        </p>
        <p className={`conn conn-${conn}`} role="status">
          <span className="conn-dot" aria-hidden="true" />
          <span className="conn-text">{CONN_TEXT[conn]}</span>
        </p>
        {exhausted && <span className="live-paused small">Live data paused</span>}
        <div className="live-more">
          <button
            ref={btnRef}
            type="button"
            className="btn btn-quiet"
            aria-expanded={open}
            aria-controls={`${uid}-pop`}
            onClick={() => setOpen((o) => !o)}
          >
            Live data
            <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true" className="chev">
              <path d="M2 4l4 4 4-4" fill="none" stroke="currentColor" strokeWidth="1.6" />
            </svg>
          </button>
          <div ref={popRef} id={`${uid}-pop`} className="live-pop" role="group" aria-label="Live data" hidden={!open}>
            <p>
              Live positions and reports come from <strong>{source}</strong>. Only times {source} marks as observed count as
              reports; between reports the position is estimated.
            </p>
            {mode.key_configured ? <p className={exhausted ? "live-warn" : ""}>{budgetText(b)}</p> : <p className="live-warn">{NO_KEY_TEXT}</p>}
            {exhausted && <p className="muted small">Trains already loaded keep their last report; new lookups resume tomorrow.</p>}
            {mode.calibration_note && <p className="muted small">{mode.calibration_note}</p>}
          </div>
        </div>
        {mode.replay_url && (
          <a className="live-replay-link" href={mode.replay_url}>
            Replay a past day
          </a>
        )}
      </div>
      {!mode.key_configured && (
        <p className="notice live-notice">
          {NO_KEY_TEXT} Find a train still works for trains already in the data.
        </p>
      )}
      {mode.key_configured && exhausted && (
        <p className="notice live-notice">{BUDGET_EXHAUSTED_TEXT}. Trains already loaded keep their last report and ETAs still count down from it.</p>
      )}
    </section>
  );
}
