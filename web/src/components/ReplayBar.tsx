import { useEffect, useRef, useState, type FormEvent } from "react";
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
  /** Look up a train number on the shown day; resolve to an error message, or null when found. */
  onFindTrain?: (trainNo: string, day: string) => Promise<string | null>;
}

const dayLabel = new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", weekday: "short", day: "numeric", month: "short" });

function TrainSearch({ day, onFind }: { day: string; onFind: (no: string, day: string) => Promise<string | null> }) {
  const [q, setQ] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const no = q.trim();
    if (!no) {
      setMsg("Type a train number, for example 12712.");
      return;
    }
    setBusy(true);
    setMsg(null);
    try {
      setMsg(await onFind(no, day));
    } finally {
      setBusy(false);
    }
  };
  return (
    <form className="train-search" role="search" onSubmit={submit}>
      <label htmlFor="train-q">Find a train</label>
      <div className="train-search-row">
        <input
          id="train-q"
          type="search"
          inputMode="numeric"
          autoComplete="off"
          placeholder="Train no."
          value={q}
          onChange={(e) => setQ(e.target.value)}
          aria-describedby="train-q-msg"
          maxLength={8}
        />
        <button type="submit" className="btn" disabled={busy}>
          {busy ? "Finding…" : "Find"}
        </button>
      </div>
      <p id="train-q-msg" className="train-search-msg" role="status">
        {msg ?? ""}
      </p>
    </form>
  );
}

const CONN_TEXT: Record<ConnState, string> = {
  idle: "Not connected",
  connecting: "Connecting to the replay stream",
  open: "Stream connected",
  reconnecting: "Stream lost, reconnecting",
  closed: "Stream closed",
};

export function ReplayBar({ at, paused, speed, conn, mock, onPaused, onSpeed, onSeek, days = [], onFindTrain }: Props) {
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
        <div className="day-row">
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
          {onFindTrain && <TrainSearch day={day} onFind={onFindTrain} />}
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
