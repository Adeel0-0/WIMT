import { useEffect, useId, useRef, useState } from "react";
import type { ConnState } from "../lib/stream";
import { SPEEDS } from "../hooks";
import { formatClock, formatIST, formatLongDate, istDayStart } from "../lib/time";
import { istInstant, istParts } from "../lib/urlState";
import { ATTRIBUTION } from "../types";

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
  liveHref?: string;
}

const dayLabel = new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", weekday: "short", day: "numeric", month: "short" });

const CONN_TEXT: Record<ConnState, string> = {
  idle: "Replay stream not connected",
  connecting: "Connecting to the replay stream",
  open: "Replay stream connected",
  reconnecting: "Replay stream lost, reconnecting",
  closed: "Replay stream closed",
};

/**
 * Compact replay status (mode, date, IST clock, play/pause, stream) that stays on every
 * replay-driven page; day, speed and the time scrubber open from "Replay controls".
 */
export function ReplayBar({ at, paused, speed, conn, mock, onPaused, onSpeed, onSeek, days = [], liveHref }: Props) {
  const { day, t } = istParts(at);
  const dayStart = Date.parse(istDayStart(at));
  const minute = Math.floor((Date.parse(at) - dayStart) / 60000);
  const [draft, setDraft] = useState<number | null>(null);
  const [open, setOpen] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const uid = useId();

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
    <section className="replay" aria-label="Replay">
      <div className="replay-row">
        <p className="replay-status">
          <span className="replay-tag" title="A replay of a held-out test day, not a live feed">
            Replay
          </span>
          <span className="replay-date">{formatLongDate(at)}</span>
          <span className="clock" aria-live="off">
            <time dateTime={at}>{formatClock(at)}</time> <abbr title="India Standard Time">IST</abbr>
          </span>
        </p>
        <button
          type="button"
          className="btn btn-play"
          onClick={() => onPaused(!paused)}
          aria-label={paused ? "Play replay" : "Pause replay"}
        >
          <svg width="14" height="14" viewBox="0 0 18 18" aria-hidden="true">
            {paused ? <path d="M5 3 L15 9 L5 15 Z" fill="currentColor" /> : <path d="M4 3h3.5v12H4zM10.5 3H14v12h-3.5z" fill="currentColor" />}
          </svg>
          <span>{paused ? "Play" : "Pause"}</span>
        </button>
        <p className={`conn conn-${conn}`} role="status">
          <span className="conn-dot" aria-hidden="true" />
          <span className="conn-text">{CONN_TEXT[conn]}</span>
        </p>
        <button
          type="button"
          className="btn btn-quiet replay-more-btn"
          aria-expanded={open}
          aria-controls={`${uid}-more`}
          onClick={() => setOpen((o) => !o)}
        >
          Replay controls
          <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true" className="chev">
            <path d="M2 4l4 4 4-4" fill="none" stroke="currentColor" strokeWidth="1.6" />
          </svg>
        </button>
      </div>

      <div id={`${uid}-more`} className="replay-more" hidden={!open}>
        {days.length > 1 && (
          <div className="day-pick">
            <label htmlFor="replay-day">Replay day</label>
            <select id="replay-day" value={days.includes(day) ? day : ""} onChange={(e) => e.target.value && onSeek(istInstant(e.target.value, t))}>
              {!days.includes(day) && <option value="">{day}</option>}
              {days.map((d) => (
                <option key={d} value={d}>
                  {dayLabel.format(new Date(d + "T00:00:00Z"))}
                </option>
              ))}
            </select>
          </div>
        )}
        <fieldset className="speeds">
          <legend>Speed</legend>
          {SPEEDS.map((s) => (
            <label key={s} className={s === speed ? "is-on" : ""}>
              <input type="radio" name="speed" value={s} checked={s === speed} onChange={() => onSpeed(s)} />
              {s}×
            </label>
          ))}
        </fieldset>
        <div className="scrubber">
          <label htmlFor="scrub">
            Time of day <span className="num muted">{formatIST(shownIso)} IST</span>
          </label>
          <input
            id="scrub"
            type="range"
            min={0}
            max={1439}
            step={1}
            value={shown}
            onChange={(e) => scrub(Number(e.target.value))}
            aria-valuetext={`${formatIST(shownIso)} IST`}
          />
          <div className="scrub-ticks" aria-hidden="true">
            {["00", "06", "12", "18", "24"].map((h) => (
              <span key={h}>{h}</span>
            ))}
          </div>
        </div>
        {liveHref && (
          <a className="btn btn-primary replay-live" href={liveHref}>
            Go live
          </a>
        )}
        <p className="attribution">
          {mock ? "Sample data built into the app. " : `Data: ${ATTRIBUTION}. `}Actual times appear only once they were reported at the
          replay time.
        </p>
      </div>
    </section>
  );
}
