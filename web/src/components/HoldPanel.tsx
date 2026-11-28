import { useState, type FormEvent } from "react";
import { useApi } from "../hooks";
import type { CorridorStation, HoldRow, RunSummary } from "../types";
import { formatIST, signedMin } from "../lib/time";
import { ErrorNote } from "./bits";
import { useMode } from "../mode";

interface Props {
  runs: RunSummary[];
  stations: CorridorStation[];
  at: string;
  serviceDate: string;
  defaultRun: string | null;
}

const MINUTES = [5, 10, 15, 30];

/** Stations still ahead of a train in its direction of travel (incl. the one it is at). */
function aheadOf(run: RunSummary | undefined, stations: CorridorStation[]): CorridorStation[] {
  if (!run) return stations;
  return stations.filter((s) => (run.direction === "down" ? s.offset_min >= run.position - 0.01 : s.offset_min <= run.position + 0.01));
}

export function HoldPanel({ runs, stations, at, serviceDate, defaultRun }: Props) {
  const api = useApi();
  const { live } = useMode();
  const running = runs.filter((r) => r.tier !== "EXCEPTION");
  const [runId, setRunId] = useState<string>("");
  const [station, setStation] = useState<string>("");
  const [minutes, setMinutes] = useState(10);
  const [result, setResult] = useState<{ rows: HoldRow[]; label: string; at: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const chosenId = runId || defaultRun || running[0]?.run_id || "";
  const chosen = running.find((r) => r.run_id === chosenId);
  const options = aheadOf(chosen, stations);
  const chosenStation = options.some((s) => s.station === station) ? station : options[0]?.station ?? "";

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!chosenId || !chosenStation) return;
    setBusy(true);
    setError(null);
    try {
      const rows = await api.hold({ stations: stations.map((s) => s.station), at, run_id: chosenId, station: chosenStation, minutes });
      setResult({ rows, label: `${chosen?.train_no ?? chosenId} held ${minutes} min at ${chosenStation}`, at });
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const trainNo = (id: string) => runs.find((r) => r.run_id === id)?.train_no ?? id.split(":")[0];

  return (
    <article className="panel hold" aria-labelledby="hold-h">
      <header className="panel-head">
        <div>
          <h2 id="hold-h">What if a train is held?</h2>
          <p className="run-meta">Propagates a hold through the timetable from {live ? "now" : "the current replay moment"}.</p>
        </div>
      </header>
      <form className="hold-form" onSubmit={submit}>
        <label>
          <span>Train</span>
          <select value={chosenId} onChange={(e) => setRunId(e.target.value)} disabled={!running.length}>
            {running.length === 0 && <option value="">No trains running</option>}
            {running.map((r) => (
              <option key={r.run_id} value={r.run_id}>
                {r.train_no} {r.direction === "down" ? "down" : "up"}, near {r.from_station}
              </option>
            ))}
          </select>
        </label>
        <label>
          <span>Held at</span>
          <select value={chosenStation} onChange={(e) => setStation(e.target.value)}>
            {options.map((s) => (
              <option key={s.station} value={s.station}>
                {s.station}
              </option>
            ))}
          </select>
        </label>
        <fieldset className="speeds minutes">
          <legend>For</legend>
          {MINUTES.map((m) => (
            <label key={m} className={m === minutes ? "is-on" : ""}>
              <input type="radio" name="hold-min" value={m} checked={m === minutes} onChange={() => setMinutes(m)} />
              {m} min
            </label>
          ))}
        </fieldset>
        <button type="submit" className="btn btn-primary" disabled={busy || !chosenId}>
          {busy ? "Running…" : "Run hold scenario"}
        </button>
      </form>
      {error && <ErrorNote error={`The scenario did not run: ${error}`} />}
      {result && (
        <section className="hypothetical" aria-live="polite" aria-labelledby="hyp-h">
          <p className="hyp-stamp" id="hyp-h">
            HYPOTHETICAL
          </p>
          <p className="small">
            {result.label}, as of {formatIST(result.at, serviceDate)} IST. Nothing here happened; it is what the timetable model implies.
          </p>
          {result.rows.length === 0 ? (
            <p className="muted">No train is affected by this hold.</p>
          ) : (
            <div className="table-wrap">
              <table className="board">
                <caption className="sr-only">Trains affected by the hypothetical hold</caption>
                <thead>
                  <tr>
                    <th scope="col">Train</th>
                    <th scope="col">At</th>
                    <th scope="col">Without hold</th>
                    <th scope="col">With hold</th>
                    <th scope="col">Change</th>
                    <th scope="col">Binding constraint</th>
                  </tr>
                </thead>
                <tbody>
                  {result.rows.map((r, i) => (
                    <tr key={`${r.run_id}-${r.station}-${r.event}-${i}`}>
                      <th scope="row" className="num">{trainNo(r.run_id)}</th>
                      <td>
                        {r.station} <span className="muted small">{r.event === "ARR" ? "arr" : "dep"}</span>
                      </td>
                      <td className="num">{formatIST(r.eta_base, serviceDate)}</td>
                      <td className="num">{formatIST(r.eta, serviceDate)}</td>
                      <td className="num delta-strong">{signedMin(r.delta_min)} min</td>
                      <td className="small">
                        {r.binding_constraint}
                        {r.binding_run_id && r.binding_run_id !== r.run_id ? ` (${trainNo(r.binding_run_id)})` : ""}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}
    </article>
  );
}
