import { useEffect, useRef } from "react";
import { useApi, useLoad } from "../hooks";
import { EXPLAIN_NOTE } from "../types";
import { ErrorNote } from "./bits";

const FEATURE_TEXT: Record<string, string> = {
  d_last: "Delay at the last report",
  evidence_age_min: "Age of the last report",
  horizon_min: "Time until the stop",
  hist_recovery_median: "Usual recovery on this stretch",
  hour_of_day: "Hour of day",
  stops_remaining: "Stops remaining",
  sched_slack_min: "Slack in the timetable",
  category: "Train category",
};

export function featureText(f: string): string {
  return FEATURE_TEXT[f] ?? f.replace(/_/g, " ");
}

/** "Why" drawer: native modal <dialog> (focus contained, Esc closes, focus returns to the trigger). */
export function ExplainDialog({ fcId, onClose }: { fcId: string; onClose: () => void }) {
  const api = useApi();
  const ref = useRef<HTMLDialogElement>(null);
  const ex = useLoad(() => api.explain(fcId), [api, fcId]);

  useEffect(() => {
    const d = ref.current;
    const opener = document.activeElement as HTMLElement | null;
    d?.showModal?.();
    return () => {
      d?.close?.();
      opener?.focus?.();
    };
  }, []);

  const contribs = ex.data?.contributions ?? [];
  const max = Math.max(1, ...contribs.map((c) => Math.abs(c.minutes)));

  return (
    <dialog
      ref={ref}
      className="drawer"
      aria-labelledby="why-h"
      // React StrictMode closes and reopens the dialog on mount; ignore that stale close event.
      onClose={() => {
        if (!ref.current?.open) onClose();
      }}
    >
      <header className="panel-head">
        <h2 id="why-h">Why this time?</h2>
        <button type="button" className="btn btn-quiet" onClick={onClose}>
          Close
        </button>
      </header>
      {ex.error && <ErrorNote error={`Could not load the explanation: ${ex.error}`} />}
      {!ex.data && !ex.error && <p className="muted">Loading…</p>}
      {ex.data && (
        <>
          {ex.data.changed.length > 0 && (
            <section>
              <h3>What changed since the previous forecast</h3>
              <ul className="reasons">
                {ex.data.changed.map((c) => (
                  <li key={c}>{c}</li>
                ))}
              </ul>
            </section>
          )}
          <section>
            <h3>What moved the estimate</h3>
            <p className="muted small">Minutes added to (right) or taken off (left) the predicted change in delay.</p>
            <ul className="diverging">
              {contribs.map((c) => {
                const w = (Math.abs(c.minutes) / max) * 50;
                return (
                  <li key={c.feature}>
                    <span className="dv-label">
                      {featureText(c.feature)}
                      {c.value !== null && c.value !== "" && <span className="muted"> ({String(c.value)})</span>}
                    </span>
                    <span className="dv-track" aria-hidden="true">
                      <span className="dv-axis" />
                      <span
                        className={`dv-bar ${c.minutes >= 0 ? "pos" : "neg"}`}
                        style={c.minutes >= 0 ? { left: "50%", width: `${w}%` } : { right: "50%", width: `${w}%` }}
                      />
                    </span>
                    <span className="dv-val num">
                      {c.minutes >= 0 ? "+" : "−"}
                      {Math.abs(c.minutes).toFixed(1)} min
                    </span>
                  </li>
                );
              })}
            </ul>
          </section>
          <p className="note" role="note">
            {ex.data.note ?? EXPLAIN_NOTE}
          </p>
        </>
      )}
    </dialog>
  );
}
