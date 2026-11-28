import { useId, useState, type FormEvent } from "react";
import type { ConnectionView, RunSummary } from "../types";
import { useApi, useLoad } from "../hooks";
import { bucket, useRider } from "../rider";
import { connectionStyle, connectionTimeline, marginText, probabilityText } from "../lib/connection";
import { formatIST } from "../lib/time";
import { ErrorNote, TierBadge } from "./bits";

const WALKS = [5, 10, 15, 20];

interface Props {
  /** Inbound fixed to the open run panel's train. Otherwise the rider picks from `runs`. */
  inboundRunId?: string;
  runs?: RunSummary[];
  /** Pre-select this transfer station when it is one of the inbound's upcoming stops. */
  defaultStation?: string | null;
  heading?: string;
}

export function ConnectionCard({ inboundRunId, runs = [], defaultStation, heading = "Catch a connection" }: Props) {
  const api = useApi();
  const { at, sessionId, serviceDate } = useRider();
  const uid = useId();
  const pickable = runs.filter((r) => r.tier !== "EXCEPTION");
  const [inPick, setInPick] = useState("");
  const inbound = inboundRunId ?? (pickable.some((r) => r.run_id === inPick) ? inPick : pickable[0]?.run_id ?? "");
  const at5 = bucket(at, 5);
  const at1 = bucket(at, 1);

  const runView = useLoad(inbound ? (s) => api.run(inbound, at1, s) : null, [api, inbound, at1]);
  const upcoming = (runView.data?.run_id === inbound ? runView.data.stops : []).filter(
    (s) => s.status !== "passed" && s.sched_arr,
  );
  const [stPick, setStPick] = useState("");
  const station =
    (upcoming.some((s) => s.station === stPick) && stPick) ||
    (defaultStation && upcoming.some((s) => s.station === defaultStation) ? defaultStation : "") ||
    upcoming.find((s) => s.station === "BZA")?.station ||
    upcoming[0]?.station ||
    "";

  const cands = useLoad(
    inbound && station ? (s) => api.connectionCandidates(inbound, station, sessionId, s) : null,
    [api, inbound, station, sessionId, at5],
  );
  const [outPick, setOutPick] = useState("");
  const candList = cands.data ?? [];
  const outbound = candList.some((c) => c.run_id === outPick) ? outPick : candList[0]?.run_id ?? "";
  const [walk, setWalk] = useState(10);
  const [result, setResult] = useState<{ view: ConnectionView; at: string; outNo: string; inNo: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const trainNo = (id: string) => id.split(":")[0];

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!inbound || !outbound || !station) return;
    setBusy(true);
    setError(null);
    try {
      const view = await api.assessConnection(
        { inbound_run_id: inbound, outbound_run_id: outbound, station, walk_min: walk, at },
        sessionId,
      );
      setResult({ view, at, inNo: runView.data?.train_no ?? trainNo(inbound), outNo: trainNo(outbound) });
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="conn-card" aria-labelledby={`${uid}-h`}>
      <h3 id={`${uid}-h`}>{heading}</h3>
      <form className="conn-form" onSubmit={submit}>
        {!inboundRunId && (
          <label>
            <span>Arriving on</span>
            <select value={inbound} onChange={(e) => setInPick(e.target.value)} disabled={!pickable.length}>
              {!pickable.length && <option value="">No trains running</option>}
              {pickable.map((r) => (
                <option key={r.run_id} value={r.run_id}>
                  {r.train_no} {r.direction}, near {r.from_station}
                </option>
              ))}
            </select>
          </label>
        )}
        <label>
          <span>Change at</span>
          <select value={station} onChange={(e) => setStPick(e.target.value)} disabled={!upcoming.length}>
            {!upcoming.length && <option value="">{runView.loading ? "Loading stops…" : "No stops ahead"}</option>}
            {upcoming.map((s) => (
              <option key={s.seq} value={s.station}>
                {s.station}, sched. {formatIST(s.sched_arr, serviceDate)}
              </option>
            ))}
          </select>
        </label>
        <label>
          <span>Onward train</span>
          <select value={outbound} onChange={(e) => setOutPick(e.target.value)} disabled={!candList.length}>
            {!candList.length && (
              <option value="">{cands.loading ? "Looking for trains…" : "No train leaves here in the next 3 h"}</option>
            )}
            {candList.map((c) => (
              <option key={c.run_id} value={c.run_id}>
                {c.train_no}, dep. {formatIST(c.sched_dep, serviceDate)}
                {c.reaches.length ? ` to ${c.reaches.join(", ")}` : ""}
              </option>
            ))}
          </select>
        </label>
        <fieldset className="speeds minutes">
          <legend>Time to change</legend>
          {WALKS.map((m) => (
            <label key={m} className={m === walk ? "is-on" : ""}>
              <input type="radio" name={`${uid}-walk`} value={m} checked={m === walk} onChange={() => setWalk(m)} />
              {m} min
            </label>
          ))}
        </fieldset>
        <button type="submit" className="btn btn-primary" disabled={busy || !outbound || !station}>
          {busy ? "Checking…" : result ? "Check again" : "Check connection"}
        </button>
      </form>
      {cands.error && <ErrorNote error={`Could not list onward trains: ${cands.error}`} />}
      {error && <ErrorNote error={`The connection check failed: ${error}`} />}
      {result && <ConnectionResult view={result.view} at={result.at} inNo={result.inNo} outNo={result.outNo} />}
    </section>
  );
}

export function ConnectionResult({ view, at, inNo, outNo }: { view: ConnectionView; at: string; inNo: string; outNo: string }) {
  const { serviceDate } = useRider();
  const st = connectionStyle(view.label);
  return (
    <div className="conn-result" aria-live="polite">
      <div className={`conn-label conn-${st.tone}`}>
        <span className="conn-glyph" aria-hidden="true">
          {st.glyph}
        </span>
        <div>
          <p className="conn-word">{st.text}</p>
          <p className="conn-meaning">{st.meaning}</p>
        </div>
      </div>
      <p className="conn-sub">
        {inNo} into {outNo} at {view.station}, {view.walk_min} min to change. As of {formatIST(at, serviceDate)} IST.{" "}
        <TierBadge tier={view.tier} />
      </p>
      <ConnectionTimeline view={view} inNo={inNo} outNo={outNo} />
      <dl className="conn-margins">
        <div>
          <dt>Worst case</dt>
          <dd className="num">{marginText(view.margin_worst_min)}</dd>
        </div>
        <div>
          <dt>Best case</dt>
          <dd className="num">{marginText(view.margin_best_min)}</dd>
        </div>
      </dl>
      <p className={`conn-prob${view.basis === "paired_history" ? " is-paired" : ""}`}>{probabilityText(view)}</p>
      {view.explanation && <p className="small">{view.explanation}</p>}
      {view.backups.length > 0 && (
        <div className="backups">
          <h4>If you miss it</h4>
          <ul>
            {view.backups.map((b) => (
              <li key={b.run_id}>
                <span className="num train-mid">{b.train_no}</span> leaves {formatIST(b.sched_dep, serviceDate)}
                {b.reaches.length > 0 && <span className="muted">, calls at {b.reaches.join(", ")}</span>}
              </li>
            ))}
          </ul>
          <p className="muted small">{view.backups[0].note}</p>
        </div>
      )}
    </div>
  );
}

const TL_W = 420;
const TL_H = 92;

/** Inbound arrival window, walk buffer (from the late end) and outbound departure window on one axis. */
export function ConnectionTimeline({ view, inNo, outNo }: { view: ConnectionView; inNo: string; outNo: string }) {
  const { serviceDate } = useRider();
  const g = connectionTimeline(view, TL_W, 14);
  if (!g) return <p className="muted small">No timeline: one of the trains has no time window right now.</p>;
  const f = (t: number) => formatIST(new Date(t).toISOString(), serviceDate);
  const desc =
    `${inNo} arrives ${f(g.inbound.t0)} to ${f(g.inbound.t1)}; walking ${view.walk_min} min from the late end takes you to ${f(g.walk.t1)}; ` +
    `${outNo} leaves ${f(g.outbound.t0)} to ${f(g.outbound.t1)}.`;
  const bar = (s: { x0: number; x1: number }) => ({ x: s.x0, width: Math.max(3, s.x1 - s.x0) });
  return (
    <figure className="conn-tl">
      <svg viewBox={`0 0 ${TL_W} ${TL_H}`} width="100%" role="img" aria-label={desc} preserveAspectRatio="xMinYMid meet">
        {g.ticks.map((t) => (
          <g key={t.t}>
            <line x1={t.x} x2={t.x} y1={8} y2={TL_H - 18} className="tl-grid" />
            <text x={t.x} y={TL_H - 4} textAnchor="middle" className="tl-tick">
              {f(t.t)}
            </text>
          </g>
        ))}
        <text x={g.inbound.x0} y={14} className="tl-lab">
          {inNo} arrives
        </text>
        <rect y={18} height={14} rx={3} className="tl-in" {...bar(g.inbound)} />
        <rect y={21} height={8} className="tl-walk" {...bar(g.walk)} />
        <text x={Math.min(g.walk.x1, TL_W - 80) + 4} y={29} className="tl-lab small-lab">
          walk {view.walk_min}
        </text>
        <rect y={46} height={14} rx={3} className="tl-out" {...bar(g.outbound)} />
        {g.schedX !== null && <line x1={g.schedX} x2={g.schedX} y1={42} y2={64} className="tl-sched" />}
        <text x={g.outbound.x0} y={74 - 2} className="tl-lab">
          {outNo} departs
        </text>
        <line x1={g.gap.x0} x2={g.gap.x1} y1={39} y2={39} className={g.gap.positive ? "tl-gap-ok" : "tl-gap-bad"} />
      </svg>
      <figcaption className="muted small">
        Solid bars: 80% windows. Striped: your {view.walk_min} min to change, counted from the late end of the arrival window. Tick on
        the departure bar: timetable. Line between them: worst-case {g.gap.positive ? "slack" : "overlap"}.
      </figcaption>
    </figure>
  );
}
