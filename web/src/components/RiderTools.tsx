import { useId, useState, type FormEvent } from "react";
import type { CrowdKind, CrowdReport, HandoffView, RunView } from "../types";
import { useApi } from "../hooks";
import { reporterId, useRider } from "../rider";
import { formatIST } from "../lib/time";
import { ErrorNote } from "./bits";
import { ApiError } from "../api/client";

const CROWD_KINDS: { v: CrowdKind; t: string }[] = [
  { v: "stopped", t: "Stopped" },
  { v: "moving_slowly", t: "Moving slowly" },
  { v: "crowded", t: "Very crowded" },
  { v: "other", t: "Something else" },
];

const STATUS_TEXT: Record<CrowdReport["status"], string> = {
  unverified: "Sent. Shown to others as unverified.",
  corroborated: "Sent. Another passenger reported the same, so it now shows as corroborated.",
  rejected: "Not shown to others.",
};

/** "Report: stopped near…" for the open run. Reports never change ETAs or labels. */
export function CrowdReportForm({ view }: { view: RunView }) {
  const api = useApi();
  const { at, sessionId, crowdChanged } = useRider();
  const uid = useId();
  const [open, setOpen] = useState(false);
  const next = view.stops.findIndex((s) => s.status === "next");
  const lastPassed = next > 0 ? next - 1 : next === -1 ? view.stops.length - 1 : -1;
  // Last passed stop and the next three: the stations the server accepts as plausible.
  const near = view.stops.slice(Math.max(0, lastPassed), Math.max(0, lastPassed) + 4);
  const [kind, setKind] = useState<CrowdKind>("stopped");
  const [station, setStation] = useState("");
  const chosen = near.some((s) => s.station === station) ? station : (near[0]?.station ?? "");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<CrowdReport | null>(null);
  const canReport = view.status === "running" && near.length > 0;

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!chosen) return;
    setBusy(true);
    setError(null);
    try {
      const r = await api.crowdReport(
        { run_id: view.run_id, kind, near_station: chosen, note: note.trim() || null, reporter: reporterId(), at },
        sessionId,
      );
      setResult(r);
      setNote("");
      crowdChanged();
    } catch (err) {
      if (err instanceof ApiError && err.status === 429) {
        setError(`Too many reports from this device. Try again${err.retryAfter ? ` in ${Math.ceil(err.retryAfter / 60)} min` : " later"}.`);
      } else setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="tool-block crowd" aria-labelledby={`${uid}-h`}>
      <h3 id={`${uid}-h`} className="sr-only">
        Passenger report
      </h3>
      {!open ? (
        <button type="button" className="btn" onClick={() => setOpen(true)} disabled={!canReport} aria-expanded={false}>
          Report: stopped near…
        </button>
      ) : (
        <form className="crowd-form" onSubmit={submit}>
          <label>
            <span>What is happening</span>
            <select value={kind} onChange={(e) => setKind(e.target.value as CrowdKind)}>
              {CROWD_KINDS.map((k) => (
                <option key={k.v} value={k.v}>
                  {k.t}
                </option>
              ))}
            </select>
          </label>
          <label>
            <span>Near</span>
            <select value={chosen} onChange={(e) => setStation(e.target.value)}>
              {near.map((s) => (
                <option key={s.seq} value={s.station}>
                  {s.station}
                  {s.status === "passed" ? " (last stop)" : s.status === "next" ? " (next stop)" : ""}
                </option>
              ))}
            </select>
          </label>
          <label className="crowd-note">
            <span>
              Note <span className="muted">(optional)</span>
            </span>
            <input
              type="text"
              maxLength={140}
              value={note}
              onChange={(e) => setNote(e.target.value)}
              aria-describedby={`${uid}-count`}
              placeholder="e.g. signal outside the station"
            />
            <span id={`${uid}-count`} className="muted small num">
              {note.length}/140
            </span>
          </label>
          <div className="row-actions">
            <button type="submit" className="btn btn-primary" disabled={busy || !chosen}>
              {busy ? "Sending…" : "Send report"}
            </button>
            <button type="button" className="btn btn-quiet" onClick={() => setOpen(false)}>
              Cancel
            </button>
          </div>
          <p className="muted small">
            Passenger reports are shown as unverified until someone else reports the same. They never change the ETA.
          </p>
        </form>
      )}
      {!canReport && !open && <p className="muted small">Reports are open while the train is running.</p>}
      {error && <ErrorNote error={`The report was not sent: ${error}`} />}
      {result && (
        <p className={`crowd-status crowd-${result.status}`} role="status">
          <b>{result.status === "unverified" ? "Unverified" : result.status === "corroborated" ? "Corroborated" : "Rejected"}</b>{" "}
          {result.status === "unverified" ? "Sent." : STATUS_TEXT[result.status]} {result.reason}
        </p>
      )}
    </section>
  );
}

/** Cab pickup / food at a stop. Cab = prefilled link the rider opens; food = SIMULATED webhook. */
export function HandoffTools({ runId, station }: { runId: string; station: string }) {
  const api = useApi();
  const { at, sessionId, serviceDate } = useRider();
  const [busy, setBusy] = useState<"cab" | "food" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [view, setView] = useState<HandoffView | null>(null);

  const go = async (kind: "cab" | "food") => {
    setBusy(kind);
    setError(null);
    try {
      setView(await api.handoff({ run_id: runId, station, kind, at }, sessionId));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="tool-block">
      <h4>At {station}</h4>
      <div className="row-actions">
        <button type="button" className="btn" disabled={busy !== null} onClick={() => go("cab")}>
          {busy === "cab" ? "Working…" : "Plan pickup"}
        </button>
        <button type="button" className="btn" disabled={busy !== null} onClick={() => go("food")}>
          {busy === "food" ? "Working…" : "Food at this stop"}
        </button>
      </div>
      {error && <ErrorNote error={`Could not plan this: ${error}`} />}
      {view && view.station === station && (
        <div className="handoff" aria-live="polite">
          <p>
            <b>{view.kind === "cab" ? "Pickup at" : "Food planned for"}</b>{" "}
            <span className="num big-time">{formatIST(view.suggested_time, serviceDate)}</span> IST
            {view.window && (
              <span className="muted">
                {" "}
                (window {formatIST(view.window[0], serviceDate)}–{formatIST(view.window[1], serviceDate)})
              </span>
            )}
          </p>
          {view.deep_link && (
            <p>
              <a href={view.deep_link} target="_blank" rel="noopener noreferrer external">
                Open the cab app with {view.station} prefilled
              </a>{" "}
              <span className="muted small">(opens an external site; you book it yourself)</span>
            </p>
          )}
          <p className="small">{view.note}</p>
          {view.simulated_webhook && (
            <section className="sim-box" aria-label="Simulation: partner webhook">
              <p className="sim-stamp">SIMULATION</p>
              <p className="small">No order is placed. This is the JSON a partner would receive:</p>
              <pre tabIndex={0}>{JSON.stringify(view.simulated_webhook, null, 2)}</pre>
            </section>
          )}
        </div>
      )}
    </div>
  );
}
