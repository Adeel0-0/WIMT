import { useApi, useLoad } from "../hooks";
import { diffMin, formatIST } from "../lib/time";
import { tierStyle } from "../lib/tier";
import { Chip, DelaySwatch, ErrorNote, TierBadge } from "./bits";
import type { CorridorStation } from "../types";
import { useStationNames } from "../stationNames";

interface Props {
  station: CorridorStation;
  at: string;
  version: number;
  serviceDate: string;
  onSelectRun: (id: string) => void;
  onClose: () => void;
}

export function StationBoard({ station, at, version, serviceDate, onSelectRun, onClose }: Props) {
  const api = useApi();
  const board = useLoad((s) => api.board(station.station, at, 120, s), [api, station.station, at, version]);
  const rows = board.data ?? [];
  const name = useStationNames()(station.station);
  return (
    <article className="panel" aria-labelledby="board-h">
      <header className="panel-head">
        <div>
          <h2 id="board-h">
            <span className="train-big">{station.station}</span>
            {name !== station.station && <span className="train-name">{name}</span>}
            {station.is_junction && <span className="train-name">Junction</span>}
          </h2>
          <p className="run-meta">Arrivals over the next two hours, IST</p>
        </div>
        <button type="button" className="btn btn-quiet" onClick={onClose} aria-label="Close station board">
          Close
        </button>
      </header>
      {board.error && <ErrorNote error={`Could not load the board: ${board.error}`} />}
      {!board.data && !board.error && <p className="muted pending">Loading arrivals…</p>}
      {board.data && rows.length === 0 && <p className="muted">No trains due here in the next two hours.</p>}
      {rows.length > 0 && (
        <div className="table-wrap">
          <table className="board">
            <caption className="sr-only">Arrivals at {station.station}</caption>
            <thead>
              <tr>
                <th scope="col">Train</th>
                <th scope="col">Scheduled</th>
                <th scope="col">Expected</th>
                <th scope="col">Data</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => {
                const f = r.forecast;
                const late = r.sched_arr && (r.actual_arr ?? f?.eta) ? diffMin((r.actual_arr ?? f!.eta)!, r.sched_arr) : null;
                return (
                  <tr key={r.run_id}>
                    <th scope="row">
                      <button type="button" className="stop-btn" onClick={() => onSelectRun(r.run_id)}>
                        <span className="num">{r.train_no}</span>
                        <span className="muted small"> {r.category ?? ""}</span>
                      </button>
                    </th>
                    <td className="num">{formatIST(r.sched_arr, serviceDate)}</td>
                    <td className="num">
                      {r.actual_arr ? (
                        <>
                          <DelaySwatch delay={late} /> Arrived {formatIST(r.actual_arr, serviceDate)}
                        </>
                      ) : f?.eta ? (
                        <>
                          <DelaySwatch delay={late} /> {formatIST(f.eta, serviceDate)}
                          {f.window && (
                            <span className="muted small">
                              {" "}
                              ({formatIST(f.window.lo, serviceDate)}–{formatIST(f.window.hi, serviceDate)})
                            </span>
                          )}
                          {f.overdue && <Chip kind="overdue">Overdue</Chip>}
                        </>
                      ) : (
                        <span className="muted">{f ? `No ETA, ${tierStyle(f.tier).label.toLowerCase()}` : "—"}</span>
                      )}
                    </td>
                    <td>{f ? <TierBadge tier={f.tier} /> : r.actual_arr ? <span className="muted small">Reported</span> : null}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </article>
  );
}
