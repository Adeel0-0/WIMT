import { forwardRef, useEffect, useId, useRef, useState, type ReactNode } from "react";
import type { RunSummary, RunView, StopForecast, StopView } from "../types";
import { useApi, useLoad } from "../hooks";
import { diffMin, formatAgo, formatDelay, formatIST, signedMin, toMs } from "../lib/time";
import { tierStyle } from "../lib/tier";
import { useStationNames, type NameOf } from "../stationNames";
import { Chip, ErrorNote, TierBadge } from "./bits";
import { ExplainDialog } from "./ExplainDialog";
import { StopAlertForm } from "./Alerts";
import { ConnectionCard } from "./Connection";
import { useMode } from "../mode";
import { CrowdReportForm, HandoffTools } from "./RiderTools";

interface Props {
  runId: string;
  at: string;
  /** Changes when the stream reports something about this run. */
  runVersion: number;
  onClose: () => void;
  /**
   * The same run as placed on the corridor/map at the same replay instant, when the view has it.
   * Only used to say "Estimated between A and B"; never required.
   */
  summary?: RunSummary | null;
}

const STATUS_TEXT: Record<RunView["status"], string> = {
  not_started: "Not started",
  running: "Running",
  completed: "Completed",
  cancelled: "Cancelled",
  diverted: "Diverted",
};

type ToolKey = "why" | "alerts" | "connection" | "reports" | "pickup";
const CLOSED: Record<ToolKey, boolean> = { why: false, alerts: false, connection: false, reports: false, pickup: false };

/** "5 min later", "3 min earlier", "as scheduled" (estimate or actual vs schedule). */
function vsSchedule(t: string, sched: string): string {
  const m = Math.round(diffMin(t, sched));
  if (m === 0) return "as scheduled";
  return m > 0 ? `${m} min later` : `${-m} min earlier`;
}

/** Stops offered under "Check arrival at": last passed, next, two after, the end of the run, and the current choice. */
export function pickerStops(stops: StopView[], selectedSeq: number | null): StopView[] {
  const n = stops.length;
  if (!n) return [];
  const next = stops.findIndex((s) => s.status === "next");
  let idx: number[];
  if (next === -1) idx = stops.every((s) => s.status === "passed") ? [n - 3, n - 2, n - 1] : [0, 1, 2, n - 1];
  else idx = [next - 1, next, next + 1, next + 2, n - 1];
  const sel = stops.findIndex((s) => s.seq === selectedSeq);
  if (sel >= 0) idx.push(sel);
  return [...new Set(idx.filter((i) => i >= 0 && i < n))].sort((a, b) => a - b).map((i) => stops[i]);
}

/** Short time hint for a stop: actual first, then the estimate, then the schedule. */
function stopHint(s: StopView, sd: string): string {
  if (s.actual_arr) return `Arrived ${formatIST(s.actual_arr, sd)}`;
  if (s.actual_dep) return `Left ${formatIST(s.actual_dep, sd)}`;
  if (s.forecast?.eta) return `Expected ${formatIST(s.forecast.eta, sd)}`;
  const sched = s.sched_arr ?? s.sched_dep;
  if (s.status === "passed") return sched ? `Passed · sch. ${formatIST(sched, sd)}` : "Passed";
  return sched ? `Scheduled ${formatIST(sched, sd)}` : "Time unavailable";
}

export function RunPanel({ runId, at, runVersion, onClose, summary }: Props) {
  const api = useApi();
  const { live } = useMode();
  const nameOf = useStationNames();
  const run = useLoad((s) => api.run(runId, at, s), [api, runId, at, runVersion]);
  const [seq, setSeq] = useState<number | null>(null);
  const [explainId, setExplainId] = useState<string | null>(null);
  const [stopsOpen, setStopsOpen] = useState(false);
  const [compare, setCompare] = useState(false);
  const [tools, setTools] = useState(CLOSED);
  const headingRef = useRef<HTMLHeadingElement>(null);
  const summaryRef = useRef<HTMLElement>(null);
  const uid = useId();

  // A different train starts from its next stop with everything folded away.
  useEffect(() => {
    setSeq(null);
    setStopsOpen(false);
    setCompare(false);
    setTools(CLOSED);
    reveal.current = true;
    headingRef.current?.focus({ preventScroll: true });
  }, [runId]);

  const v = run.data && run.data.run_id === runId ? run.data : null;
  // Once this train's data is in (layout settled), bring the panel into view if its top is off
  // screen or low on it, e.g. below the line or map on a phone. Focus stays on the heading.
  const reveal = useRef(true);
  useEffect(() => {
    if (!v || !reveal.current) return;
    const id = requestAnimationFrame(() => {
      reveal.current = false;
      const art = headingRef.current?.closest("article");
      const top = art?.getBoundingClientRect().top;
      if (art && top !== undefined && (top < 0 || top > window.innerHeight * 0.6)) art.scrollIntoView({ block: "start" });
      if (document.activeElement === document.body) headingRef.current?.focus({ preventScroll: true });
    });
    return () => cancelAnimationFrame(id);
  }, [v]);
  const stops = v?.stops ?? [];
  const nextStop = stops.find((s) => s.status === "next") ?? null;
  // A deliberate choice (seq) stays put as the clock moves; otherwise follow the next stop.
  const selected = stops.find((s) => s.seq === seq) ?? nextStop ?? stops[stops.length - 1] ?? null;
  const sd = v?.service_date ?? "";
  const ended = v ? v.status === "completed" || v.status === "cancelled" : false;

  const choose = (n: number, focusSummary: boolean) => {
    setSeq(n);
    if (focusSummary) {
      setStopsOpen(false);
      requestAnimationFrame(() => summaryRef.current?.focus());
    }
  };
  const openTool = (k: ToolKey) => {
    setTools((t) => ({ ...t, [k]: true }));
    // After React has opened it: move focus to its summary so keyboard users land in the tool.
    setTimeout(() => {
      const el = document.getElementById(`${uid}-tool-${k}`);
      el?.querySelector("summary")?.focus({ preventScroll: true });
      el?.scrollIntoView({ block: "nearest" });
    }, 0);
  };
  const tool = (k: ToolKey, title: ReactNode, children: ReactNode) => (
    <details
      className="tool"
      id={`${uid}-tool-${k}`}
      open={tools[k]}
      onToggle={(e) => {
        const open = (e.currentTarget as HTMLDetailsElement).open;
        setTools((t) => (t[k] === open ? t : { ...t, [k]: open }));
      }}
    >
      <summary>{title}</summary>
      <div className="tool-body">{children}</div>
    </details>
  );

  const est = summary && summary.run_id === runId && summary.to_station && summary.from_station !== summary.to_station ? summary : null;

  return (
    <article className="panel run-panel" aria-labelledby={`${uid}-h`}>
      <header className="run-head">
        <div className="run-title">
          <p className="run-kicker">
            <span className="num run-no">{v?.train_no ?? runId.split(":")[0]}</span>
            {v && (
              <>
                {v.category && <span>{v.category}</span>}
                <span className={`run-status run-status-${v.status}`}>{STATUS_TEXT[v.status]}</span>
                <TierBadge tier={v.tier} />
              </>
            )}
          </p>
          <h2 id={`${uid}-h`} ref={headingRef} tabIndex={-1}>
            {v?.train_name || `Train ${v?.train_no ?? runId.split(":")[0]}`}
          </h2>
        </div>
        <button type="button" className="btn btn-quiet btn-small" onClick={onClose} aria-label="Close train details">
          Close
        </button>
      </header>

      {run.error && !v && <ErrorNote error={`Could not load this train: ${run.error}`} />}
      {!v && !run.error && <p className="muted pending">Loading train…</p>}

      {v && (
        <>
          {(v.tier === "DARK" || v.tier === "EXCEPTION") && (
            <p className="notice" role="note">
              {tierStyle(v.tier).meaning}
            </p>
          )}

          {stops.length > 0 && (
            <div className="picker" role="group" aria-labelledby={`${uid}-pick`}>
              <p id={`${uid}-pick`} className="picker-label">
                Check arrival at
              </p>
              <ul className="picker-list">
                {pickerStops(stops, selected?.seq ?? null).map((s) => (
                  <li key={s.seq}>
                    <button
                      type="button"
                      className={`choice st-${s.status}`}
                      aria-pressed={s.seq === selected?.seq}
                      onClick={() => choose(s.seq, false)}
                    >
                      <span className="choice-name">{nameOf(s.station)}</span>
                      <span className="choice-hint">
                        {s.status === "next" ? "Next stop" : s.status === "passed" ? "Passed" : stopHint(s, sd)}
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          )}

          {selected ? (
            <StopSummary
              ref={summaryRef}
              stop={selected}
              sd={sd}
              nameOf={nameOf}
              actions={
                selected.status !== "passed" && !ended ? (
                  <div className="summary-actions">
                    <button type="button" className="btn btn-small" onClick={() => openTool("alerts")}>
                      Alert me
                    </button>
                    {v.status !== "diverted" && (
                      <button type="button" className="btn btn-small" onClick={() => openTool("connection")}>
                        Check a connection
                      </button>
                    )}
                  </div>
                ) : null
              }
            />
          ) : (
            <p className="muted">This run has no stops to show.</p>
          )}

          <div className="run-location">
            {est && (
              <p className="loc-est">
                {est.position_inferred ? "Estimated between" : "Between"} {nameOf(est.from_station)} and {nameOf(est.to_station!)}
              </p>
            )}
            {v.evidence ? (
              <>
                <p className={est ? "loc-last" : "loc-est"}>
                  Last report at {nameOf(v.evidence.station)} · {formatAgo(v.evidence.age_min)}
                </p>
                <p className="muted small">
                  {v.evidence.event === "ARR" ? "Arrived" : "Left"} {formatIST(v.evidence.at, sd)} · {formatDelay(v.evidence.delay_min)}
                  {est?.position_inferred
                    ? live
                      ? " · position between reports is estimated from the last report and the timetable"
                      : " · position between reports is estimated, not GPS"
                    : ""}
                </p>
              </>
            ) : (
              <p className="loc-est">No report received yet for this run.</p>
            )}
          </div>

          <div className="stops-disclosure">
            <button
              type="button"
              className="disclosure-btn"
              aria-expanded={stopsOpen}
              aria-controls={`${uid}-stops`}
              onClick={() => setStopsOpen((o) => !o)}
            >
              View stops <span className="muted small">({stops.length})</span>
              <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true" className="chev">
                <path d="M2 4l4 4 4-4" fill="none" stroke="currentColor" strokeWidth="1.6" />
              </svg>
            </button>
            <div id={`${uid}-stops`} hidden={!stopsOpen}>
              <RouteTimeline view={v} selectedSeq={selected?.seq ?? null} nameOf={nameOf} onSelect={(n) => choose(n, true)} />
              <button
                type="button"
                className="disclosure-btn disclosure-sub"
                aria-expanded={compare}
                aria-controls={`${uid}-compare`}
                onClick={() => setCompare((c) => !c)}
              >
                Compare times
                <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true" className="chev">
                  <path d="M2 4l4 4 4-4" fill="none" stroke="currentColor" strokeWidth="1.6" />
                </svg>
              </button>
              <div id={`${uid}-compare`} hidden={!compare}>
                <StopTable view={v} selectedSeq={selected?.seq ?? null} onSelect={(n) => choose(n, false)} />
              </div>
            </div>
          </div>

          <section className="trip-tools" aria-labelledby={`${uid}-tools`}>
            <h3 id={`${uid}-tools`}>Trip tools</h3>
            {selected && (
              <StopTools
                key={`${runId}-${selected.seq}`}
                runId={runId}
                stop={selected}
                at={at}
                runVersion={runVersion}
                serviceDate={sd}
                nameOf={nameOf}
                onExplain={setExplainId}
                tool={tool}
              />
            )}
            {tool(
              "connection",
              "Check a connection",
              !ended ? (
                <ConnectionCard
                  key={runId}
                  inboundRunId={runId}
                  defaultStation={selected?.status !== "passed" ? selected?.station : null}
                  heading={`Change trains from ${v.train_no}`}
                />
              ) : (
                <p className="muted">This run has {v.status === "cancelled" ? "been cancelled" : "finished"}, so there is nothing to connect from.</p>
              ),
            )}
            {tool("reports", "Passenger reports", <CrowdReportForm view={v} />)}
          </section>
        </>
      )}
      {explainId && <ExplainDialog fcId={explainId} onClose={() => setExplainId(null)} />}
    </article>
  );
}


/** The chosen stop: actual if reported, else the estimate and its range, else why there is none. */
const StopSummary = forwardRef<HTMLElement, { stop: StopView; sd: string; nameOf: NameOf; actions: ReactNode }>(function StopSummary(
  { stop, sd, nameOf, actions },
  ref,
) {
  const f = stop.forecast;
  const sched = stop.sched_arr ?? stop.sched_dep;
  const actual = stop.actual_arr ?? stop.actual_dep ?? null;
  const uid = useId();
  let primary: string;
  let range: string | null = null;
  let compareTo: string | null = null;
  if (actual) {
    primary = `${stop.actual_arr ? "Arrived" : "Left"} ${formatIST(actual, sd)}`;
    compareTo = actual;
  } else if (f?.eta) {
    primary = `Expected at ${formatIST(f.eta, sd)}`;
    if (f.window) range = `Between ${formatIST(f.window.lo, sd)} and ${formatIST(f.window.hi, sd)}`;
    compareTo = f.eta;
  } else if (f) {
    primary = "Arrival time unavailable";
  } else if (stop.status === "passed") {
    primary = "Passed, no time reported";
  } else {
    primary = "No estimate for this stop";
  }
  return (
    <section ref={ref} tabIndex={-1} className={`summary${actual ? " is-actual" : f?.eta ? " is-estimate" : " is-none"}`} aria-labelledby={`${uid}-h`}>
      <h3 id={`${uid}-h`} className="summary-station">
        {nameOf(stop.station)}
        {nameOf(stop.station) !== stop.station && <span className="muted code"> {stop.station}</span>}
        <span className="summary-state">
          {stop.status === "next" ? "Next stop" : stop.status === "passed" ? "Passed" : "Upcoming"}
        </span>
      </h3>
      <p className="summary-time num">{primary}</p>
      {range && <p className="summary-range num">{range}</p>}
      {f?.overdue && !actual && (
        <p>
          <Chip kind="overdue">Past the expected time</Chip>
        </p>
      )}
      {sched && (
        <p className="summary-sched num">
          Scheduled {formatIST(sched, sd)}
          {compareTo && <> · {actual ? formatDelay(diffMin(actual, sched)) : vsSchedule(compareTo, sched)}</>}
        </p>
      )}
      {!actual && f && !f.eta && <p className="muted small">{tierStyle(f.tier).meaning}</p>}
      {!actual && f?.carry_forward && (
        <p className="muted small num">If the current delay continues: {formatIST(f.carry_forward, sd)}</p>
      )}
      {!actual && f?.reasons && f.reasons.length > 0 && (
        <ul className="reasons">
          {f.reasons.map((r) => (
            <li key={r}>{r}</li>
          ))}
        </ul>
      )}
      {actual && <p className="muted small">Reported time</p>}
      {actions}
    </section>
  );
});

/** Every stop in travel order; pick one to make it the chosen stop. */
function RouteTimeline({ view, selectedSeq, nameOf, onSelect }: { view: RunView; selectedSeq: number | null; nameOf: NameOf; onSelect: (n: number) => void }) {
  const sd = view.service_date;
  return (
    <ol className="route-tl" aria-label={`Stops of ${view.train_no} in travel order`}>
      {view.stops.map((s) => (
        <li key={s.seq} className={`tl-${s.status}`}>
          <button
            type="button"
            className="tl-stop"
            aria-pressed={s.seq === selectedSeq}
            aria-current={s.status === "next" ? "step" : undefined}
            onClick={() => onSelect(s.seq)}
          >
            <span className="tl-dot" aria-hidden="true" />
            <span className="tl-name">
              {nameOf(s.station)}
              {nameOf(s.station) !== s.station && <span className="muted code"> {s.station}</span>}
              {s.status === "next" && <span className="tl-flag">Next</span>}
            </span>
            <span className="tl-time num">{stopHint(s, sd)}</span>
          </button>
        </li>
      ))}
    </ol>
  );
}

/** Per-stop tools: explanation and history, alerts, pickup and food. Keyed by run + stop. */
function StopTools(props: {
  runId: string;
  stop: StopView;
  at: string;
  runVersion: number;
  serviceDate: string;
  nameOf: NameOf;
  onExplain: (fc: string) => void;
  tool: (k: ToolKey, title: ReactNode, children: ReactNode) => ReactNode;
}) {
  const { runId, stop, at, runVersion, serviceDate, nameOf, onExplain, tool } = props;
  const api = useApi();
  const hist = useLoad((s) => api.history(runId, stop.seq, at, s), [api, runId, stop.seq, runVersion, at]);
  const f = stop.forecast;
  const name = nameOf(stop.station);
  return (
    <>
      {tool(
        "why",
        "Why this time?",
        <>
          {f?.eta ? (
            <p className="muted small">
              The estimate starts from the last report and how trains ran on this stretch on past days. The range is the model&rsquo;s 80%
              window.
            </p>
          ) : (
            <p className="muted small">{stop.status === "passed" ? "Already passed; the actual time is under Compare times." : "No estimate for this stop right now."}</p>
          )}
          {f?.eta && (
            <button type="button" className="btn btn-small" onClick={() => onExplain(f.fc_id)}>
              What moved this estimate
            </button>
          )}
          <div className="history">
            <h4>How the estimate moved</h4>
            {hist.data && hist.data.length > 1 ? (
              <Sparkline points={hist.data} sched={stop.sched_arr} serviceDate={serviceDate} />
            ) : (
              <p className="muted small">{hist.loading ? "Loading…" : hist.error ? `Could not load the history: ${hist.error}` : "Not enough revisions yet to draw a history."}</p>
            )}
          </div>
        </>,
      )}
      {tool(
        "alerts",
        `Alert me about ${name}`,
        stop.status !== "passed" ? (
          <StopAlertForm runId={runId} station={stop.station} hasEta={!!f?.eta} />
        ) : (
          <p className="muted">The train has passed this stop. Choose a stop ahead to set an alert.</p>
        ),
      )}
      {tool(
        "pickup",
        "Pickup and food",
        stop.status !== "passed" ? (
          <HandoffTools runId={runId} station={stop.station} />
        ) : (
          <p className="muted">The train has passed this stop. Choose a stop ahead to plan a pickup or food.</p>
        ),
      )}
    </>
  );
}

/** Same minute scale on every row: the bar spans ±SPAN_MIN around the model ETA. */
const SPAN_MIN = 30;

/** Window drawn as a small range bar; tick = model ETA, hollow dot = carry-forward (clamped to the edge). */
function RangeBar({ s }: { s: StopView }) {
  const f = s.forecast;
  if (!f?.window || !f.eta) return null;
  const W = 92;
  const c = toMs(f.eta)!;
  const xs = (iso: string | null | undefined) => {
    const m = toMs(iso ?? null);
    if (m === null) return null;
    const v = (m - c) / 60000;
    return W / 2 + (Math.max(-SPAN_MIN, Math.min(SPAN_MIN, v)) / SPAN_MIN) * (W / 2 - 3);
  };
  const lo = xs(f.window.lo)!;
  const hi = xs(f.window.hi)!;
  const eta = xs(f.eta)!;
  const sch = xs(f.carry_forward);
  return (
    <svg className="rangebar" width={W} height={14} viewBox={`0 0 ${W} 14`} aria-hidden="true">
      <line x1={0} x2={W} y1={7} y2={7} className="rb-axis" />
      <rect x={lo} y={3} width={Math.max(2, hi - lo)} height={8} rx={4} className="rb-window" />
      {sch !== null && <circle cx={sch} cy={7} r={2.6} className="rb-sched" />}
      <rect x={eta - 1.25} y={1} width={2.5} height={12} className="rb-eta" />
    </svg>
  );
}

function StopTable({ view, selectedSeq, onSelect }: { view: RunView; selectedSeq: number | null; onSelect: (n: number) => void }) {
  const sd = view.service_date;
  return (
    <div className="table-wrap" tabIndex={0} role="region" aria-label={`Time comparison for ${view.train_no}`}>
      <table className="stops">
        <caption className="sr-only">
          Stops of train {view.train_no} with schedule, the time if the current delay continues, the model estimate and actual times (IST)
        </caption>
        <thead>
          <tr>
            <th scope="col">Station</th>
            <th scope="col">Scheduled</th>
            <th scope="col" title="Scheduled time plus the delay at the last report (carry-forward)">
              If the delay continues
            </th>
            <th scope="col">Model estimate, 80% window</th>
            <th scope="col">Actual</th>
          </tr>
        </thead>
        <tbody>
          {view.stops.map((s) => {
            const f = s.forecast;
            const actual = s.actual_arr ?? s.actual_dep ?? null;
            const sched = s.sched_arr ?? s.sched_dep;
            return (
              <tr key={s.seq} className={`st-${s.status}${s.seq === selectedSeq ? " is-selected" : ""}`}>
                <th scope="row">
                  <button type="button" className="stop-btn" aria-pressed={s.seq === selectedSeq} onClick={() => onSelect(s.seq)}>
                    <span className="stop-dot" aria-hidden="true" />
                    {s.station}
                    {s.status === "next" && <span className="sr-only"> (next stop)</span>}
                  </button>
                </th>
                <td className="num">{formatIST(sched, sd)}</td>
                <td className="num muted">{f?.carry_forward ? formatIST(f.carry_forward, sd) : "—"}</td>
                <td className="eta-cell">
                  {f?.eta ? (
                    <>
                      <span className="num eta">{formatIST(f.eta, sd)}</span>
                      <RangeBar s={s} />
                      {f.window && (
                        <span className="num window-text">
                          {formatIST(f.window.lo, sd)}–{formatIST(f.window.hi, sd)}
                        </span>
                      )}
                      {f.overdue && <Chip kind="overdue">Overdue</Chip>}
                    </>
                  ) : f ? (
                    <span className="muted">No ETA ({tierStyle(f.tier).label.toLowerCase()})</span>
                  ) : (
                    <span className="muted">—</span>
                  )}
                </td>
                <td className="num">
                  {actual ? (
                    <>
                      {formatIST(actual, sd)}
                      {sched && <span className="delta"> {signedMin(diffMin(actual, sched))}</span>}
                    </>
                  ) : (
                    <span className="muted">—</span>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <p className="muted small table-note">
        Bar: the 80% window on a ±30 min scale around the model estimate (tick); the hollow dot is the time if the current delay continues
        (carry-forward). Times IST; +1 means the next day.
      </p>
    </div>
  );
}

/** Predicted delay at this stop (ETA − schedule) per issue time, with the window as a band. */
export function Sparkline({ points, sched, serviceDate }: { points: StopForecast[]; sched: string | null; serviceDate: string }) {
  const pts = points.filter((p) => p.eta);
  if (pts.length < 2 || !sched) return null;
  const W = 300;
  const H = 86;
  const P = { l: 34, r: 8, t: 8, b: 18 };
  const t0 = toMs(pts[0].issued_at)!;
  const t1 = toMs(pts[pts.length - 1].issued_at)!;
  const d = (iso: string) => diffMin(iso, sched);
  const vals = pts.flatMap((p) => [d(p.eta!), p.window ? d(p.window.lo) : d(p.eta!), p.window ? d(p.window.hi) : d(p.eta!)]);
  let lo = Math.min(...vals, 0);
  let hi = Math.max(...vals, 5);
  if (hi - lo < 10) hi = lo + 10;
  lo = Math.floor(lo / 5) * 5;
  hi = Math.ceil(hi / 5) * 5;
  const x = (iso: string) => P.l + ((toMs(iso)! - t0) / Math.max(1, t1 - t0)) * (W - P.l - P.r);
  const y = (v: number) => P.t + (1 - (v - lo) / (hi - lo)) * (H - P.t - P.b);
  const line = pts.map((p, i) => `${i ? "L" : "M"}${x(p.issued_at).toFixed(1)},${y(d(p.eta!)).toFixed(1)}`).join(" ");
  const band =
    pts.map((p, i) => `${i ? "L" : "M"}${x(p.issued_at).toFixed(1)},${y(d(p.window?.hi ?? p.eta!)).toFixed(1)}`).join(" ") +
    " " +
    [...pts].reverse().map((p) => `L${x(p.issued_at).toFixed(1)},${y(d(p.window?.lo ?? p.eta!)).toFixed(1)}`).join(" ") +
    " Z";
  const lastP = pts[pts.length - 1];
  const desc = `Predicted delay went from ${Math.round(d(pts[0].eta!))} to ${Math.round(d(lastP.eta!))} minutes over ${pts.length} revisions.`;
  return (
    <svg className="spark" viewBox={`0 0 ${W} ${H}`} width="100%" role="img" aria-label={desc}>
      <path d={band} className="spark-band" />
      {lo <= 0 && hi >= 0 && <line x1={P.l} x2={W - P.r} y1={y(0)} y2={y(0)} className="spark-zero" />}
      <path d={line} className="spark-line" />
      {pts.map((p) => (
        <circle key={p.fc_id} cx={x(p.issued_at)} cy={y(d(p.eta!))} r={2.2} className="spark-pt" />
      ))}
      <text x={P.l - 4} y={y(hi) + 4} textAnchor="end" className="spark-axis">{signedMin(hi)}</text>
      <text x={P.l - 4} y={y(lo) + 2} textAnchor="end" className="spark-axis">{signedMin(lo)}</text>
      <text x={P.l} y={H - 4} className="spark-axis">{formatIST(pts[0].issued_at, serviceDate)}</text>
      <text x={W - P.r} y={H - 4} textAnchor="end" className="spark-axis">{formatIST(lastP.issued_at, serviceDate)}</text>
    </svg>
  );
}
