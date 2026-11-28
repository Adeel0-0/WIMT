import { useEffect, useRef, useState } from "react";
import type { RunView, StopForecast, StopView } from "../types";
import { useApi, useLoad } from "../hooks";
import { diffMin, formatAgo, formatDelay, formatIST, signedMin, toMs } from "../lib/time";
import { tierStyle } from "../lib/tier";
import { Chip, ErrorNote, TierBadge } from "./bits";
import { ExplainDialog } from "./ExplainDialog";
import { StopAlertForm } from "./Alerts";
import { ConnectionCard } from "./Connection";
import { CrowdReportForm, HandoffTools } from "./RiderTools";

interface Props {
  runId: string;
  at: string;
  /** Changes when the stream reports something about this run. */
  runVersion: number;
  onClose: () => void;
}

const STATUS_TEXT: Record<RunView["status"], string> = {
  not_started: "Not started",
  running: "Running",
  completed: "Completed",
  cancelled: "Cancelled",
  diverted: "Diverted",
};

export function RunPanel({ runId, at, runVersion, onClose }: Props) {
  const api = useApi();
  const run = useLoad((s) => api.run(runId, at, s), [api, runId, at, runVersion]);
  const [seq, setSeq] = useState<number | null>(null);
  const [explainId, setExplainId] = useState<string | null>(null);
  const headingRef = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    setSeq(null);
    headingRef.current?.focus();
  }, [runId]);

  const v = run.data && run.data.run_id === runId ? run.data : null;
  const nextStop = v?.stops.find((s) => s.status === "next") ?? null;
  const selected = v?.stops.find((s) => s.seq === seq) ?? nextStop;

  return (
    <article className="panel run-panel" aria-labelledby="run-heading">
      <header className="panel-head">
        <div>
          <h2 id="run-heading" ref={headingRef} tabIndex={-1}>
            <span className="train-big">{v?.train_no ?? runId.split(":")[0]}</span>
            {v?.train_name && <span className="train-name">{v.train_name}</span>}
          </h2>
          {v && (
            <p className="run-meta">
              <span>{v.category ?? "Category unknown"}</span>
              <span>{STATUS_TEXT[v.status]}</span>
              <TierBadge tier={v.tier} />
            </p>
          )}
        </div>
        <button type="button" className="btn btn-quiet" onClick={onClose} aria-label="Close train details">
          Close
        </button>
      </header>

      {run.error && !v && <ErrorNote error={`Could not load this train: ${run.error}`} />}
      {!v && !run.error && <p className="muted">Loading train…</p>}

      {v && (
        <>
          <p className="last-seen">
            {v.evidence
              ? `Last seen at ${v.evidence.station} · ${formatAgo(v.evidence.age_min)} · ${formatDelay(v.evidence.delay_min)}`
              : "No report received yet for this run."}
          </p>
          {(v.tier === "DARK" || v.tier === "EXCEPTION") && (
            <p className="notice" role="note">
              {tierStyle(v.tier).meaning}
            </p>
          )}

          <StopTable view={v} selectedSeq={selected?.seq ?? null} onSelect={setSeq} />

          {selected && (
            <StopDetail
              key={`${runId}-${selected.seq}`}
              runId={runId}
              stop={selected}
              at={at}
              runVersion={runVersion}
              serviceDate={v.service_date}
              onExplain={setExplainId}
            />
          )}

          <CrowdReportForm view={v} />
          {v.status !== "completed" && v.status !== "cancelled" && (
            <ConnectionCard key={runId} inboundRunId={runId} defaultStation={selected?.status !== "passed" ? selected?.station : null} />
          )}
        </>
      )}
      {explainId && <ExplainDialog fcId={explainId} onClose={() => setExplainId(null)} />}
    </article>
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
    <div className="table-wrap">
      <table className="stops">
        <caption className="sr-only">Stops of train {view.train_no} with schedule, carry-forward, model ETA and actual times (IST)</caption>
        <thead>
          <tr>
            <th scope="col">Station</th>
            <th scope="col">Scheduled</th>
            <th scope="col" title="Scheduled time plus the delay at the last report">Carry-forward</th>
            <th scope="col">Model ETA, 80% window</th>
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
        Bar: the 80% window on a ±30 min scale around the model ETA (tick); the hollow dot is carry-forward. Times IST; +1 means the next
        day.
      </p>
    </div>
  );
}

function StopDetail(props: {
  runId: string;
  stop: StopView;
  at: string;
  runVersion: number;
  serviceDate: string;
  onExplain: (fc: string) => void;
}) {
  const { runId, stop, at, runVersion, serviceDate, onExplain } = props;
  const api = useApi();
  const hist = useLoad((s) => api.history(runId, stop.seq, at, s), [api, runId, stop.seq, runVersion, at]);
  const f = stop.forecast;
  return (
    <section className="stop-detail" aria-labelledby="stop-detail-h">
      <h3 id="stop-detail-h">
        {stop.station}
        {stop.status === "next" ? ", next stop" : ""}
      </h3>
      {f?.reasons && f.reasons.length > 0 && (
        <ul className="reasons">
          {f.reasons.map((r) => (
            <li key={r}>{r}</li>
          ))}
        </ul>
      )}
      {!f && <p className="muted">{stop.status === "passed" ? "Already passed; the actual time is shown above." : "No forecast for this stop."}</p>}
      <div className="history">
        <h4>How the ETA moved</h4>
        {hist.data && hist.data.length > 1 ? (
          <Sparkline points={hist.data} sched={stop.sched_arr} serviceDate={serviceDate} />
        ) : (
          <p className="muted">{hist.loading ? "Loading…" : "Not enough revisions yet to draw a history."}</p>
        )}
      </div>
      {f?.eta && (
        <button type="button" className="btn" onClick={() => onExplain(f.fc_id)}>
          Why this ETA
        </button>
      )}
      {stop.status !== "passed" && (
        <div className="rider-tools">
          <StopAlertForm runId={runId} station={stop.station} hasEta={!!f?.eta} />
          <HandoffTools runId={runId} station={stop.station} />
        </div>
      )}
    </section>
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
