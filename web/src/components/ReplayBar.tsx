import { useEffect, useRef, useState } from "react";
import type { ConnState } from "../lib/stream";
import { SPEEDS } from "../hooks";
import { formatClock, formatIST, istDayStart } from "../lib/time";
import { istInstant, istParts } from "../lib/urlState";

interface Props {
  at: string;
  paused: boolean;
  speed: number;
  conn: ConnState;
  mock: boolean;
  onPaused: (p: boolean) => void;
  onSpeed: (s: number) => void;
  onSeek: (at: string) => void;
  /** Replay days the user can pick (replay_info.first_day..last_day). */
  days?: string[];
  /** Link back to the live app when this replay is mounted next to one (/mode live_url). */
  liveUrl?: string | null;
}

const dayFmt = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", weekday: "short", day: "numeric", month: "short" });
const dayLabel = new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", weekday: "short", day: "numeric", month: "short" });

/** "Sat 28 Nov" in IST. */
export const shortDay = (iso: string) => dayFmt.format(new Date(iso)).replace(",", "");

const CONN_PROBLEM: Partial<Record<ConnState, string>> = {
  idle: "Not connected",
  connecting: "Connecting…",
  reconnecting: "Reconnecting…",
  closed: "Disconnected",
};

/** Silent when the stream is fine; a word appears only when it is not. */
export function ConnDot({ conn }: { conn: ConnState }) {
  const problem = CONN_PROBLEM[conn];
  return (
    <span className={`conn conn-${conn}`} role="status">
      <span className="conn-dot" aria-hidden="true" />
      {problem ? <span className="conn-text">{problem}</span> : <span className="sr-only">Connected</span>}
    </span>
  );
}

/** One row: day, clock, play/pause, speed and the time of day as a slider. */
export function ReplayBar({ at, paused, speed, conn, onPaused, onSpeed, onSeek, days = [], liveUrl = null }: Props) {
  const { day, t } = istParts(at);
  const dayStart = Date.parse(istDayStart(at));
  const minute = Math.floor((Date.parse(at) - dayStart) / 60000);
  const [draft, setDraft] = useState<number | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => () => {
    if (timer.current) clearTimeout(timer.current);
  }, []);

  const scrub = (m: number) => {
    setDraft(m);
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => {
      onSeek(new Date(dayStart + m * 60000).toISOString());
      setDraft(null);
    }, 250);
  };

  const shown = draft ?? Math.min(1439, Math.max(0, minute));
  const shownIso = new Date(dayStart + shown * 60000).toISOString();

  return (
    <section className="sbar is-replay" aria-label="Replay">
      <span className="sbar-tag replay-tag" title="A past day played back">
        Replay
      </span>
      {days.length > 1 ? (
        <select
          className="sbar-select"
          aria-label="Day"
          value={days.includes(day) ? day : ""}
          onChange={(e) => e.target.value && onSeek(istInstant(e.target.value, t))}
        >
          {!days.includes(day) && <option value="">{day}</option>}
          {days.map((d) => (
            <option key={d} value={d}>
              {dayLabel.format(new Date(d + "T00:00:00Z")).replace(",", "")}
            </option>
          ))}
        </select>
      ) : (
        <span className="sbar-day">{shortDay(at)}</span>
      )}
      <span className="clock" aria-live="off">
        <time dateTime={at}>{formatClock(draft === null ? at : shownIso)}</time>
      </span>
      <button type="button" className="btn btn-icon" onClick={() => onPaused(!paused)} aria-label={paused ? "Play replay" : "Pause replay"}>
        <svg width="16" height="16" viewBox="0 0 18 18" aria-hidden="true">
          {paused ? <path d="M5 3 L15 9 L5 15 Z" fill="currentColor" /> : <path d="M4 3h3.5v12H4zM10.5 3H14v12h-3.5z" fill="currentColor" />}
        </svg>
      </button>
      <select className="sbar-select sbar-speed" aria-label="Speed" value={speed} onChange={(e) => onSpeed(Number(e.target.value))}>
        {SPEEDS.map((s) => (
          <option key={s} value={s}>
            {s}×
          </option>
        ))}
      </select>
      <input
        className="sbar-scrub"
        type="range"
        min={0}
        max={1439}
        step={1}
        value={shown}
        onChange={(e) => scrub(Number(e.target.value))}
        aria-label="Time of day"
        aria-valuetext={`${formatIST(shownIso)} IST`}
      />
      <ConnDot conn={conn} />
      {liveUrl && (
        <a className="sbar-link" href={liveUrl}>
          Live
        </a>
      )}
    </section>
  );
}
