import { useEffect, useRef, useState } from "react";
import type { ConnState } from "../lib/stream";
import { SPEEDS } from "../hooks";
import { formatClock, formatIST, formatLongDate, istDayStart } from "../lib/time";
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
}

const CONN_TEXT: Record<ConnState, string> = {
  idle: "Not connected",
  connecting: "Connecting to the replay stream",
  open: "Stream connected",
  reconnecting: "Stream lost, reconnecting",
  closed: "Stream closed",
};

export function ReplayBar({ at, paused, speed, conn, mock, onPaused, onSpeed, onSeek }: Props) {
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
    <section className="replay" aria-label="Replay controls">
      <div className="replay-clock">
        <p className="replay-badge">
          <span className="rec" aria-hidden="true" />
          REPLAY of a held-out test day{mock ? " (mock data)" : ""}
        </p>
        <p className="clock" aria-live="off">
          <time dateTime={at}>{formatClock(at)}</time>
          <span className="clock-tz">IST</span>
        </p>
        <p className="clock-date">{formatLongDate(at)}</p>
      </div>

      <div className="replay-controls">
        <div className="transport">
          <button
            type="button"
            className="btn btn-play"
            onClick={() => onPaused(!paused)}
            aria-label={paused ? "Play replay" : "Pause replay"}
          >
            <svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true">
              {paused ? <path d="M5 3 L15 9 L5 15 Z" fill="currentColor" /> : <path d="M4 3h3.5v12H4zM10.5 3H14v12h-3.5z" fill="currentColor" />}
            </svg>
            <span>{paused ? "Play" : "Pause"}</span>
          </button>
          <fieldset className="speeds">
            <legend className="sr-only">Replay speed</legend>
            {SPEEDS.map((s) => (
              <label key={s} className={s === speed ? "is-on" : ""}>
                <input type="radio" name="speed" value={s} checked={s === speed} onChange={() => onSpeed(s)} />
                {s}×
              </label>
            ))}
          </fieldset>
          <p className={`conn conn-${conn}`} role="status">
            <span className="conn-dot" aria-hidden="true" />
            {CONN_TEXT[conn]}
          </p>
        </div>
        <div className="scrubber">
          <label htmlFor="scrub" className="sr-only">
            Replay time of day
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
            {["00", "03", "06", "09", "12", "15", "18", "21", "24"].map((h) => (
              <span key={h}>{h}</span>
            ))}
          </div>
        </div>
        <p className="attribution">
          Data: {ATTRIBUTION}. Actual times appear only once they were reported at the replay time.
        </p>
      </div>
    </section>
  );
}
