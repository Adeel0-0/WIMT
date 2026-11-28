import { useEffect, useState } from "react";
import type { ReplayInfo } from "../types";
import { useApi, useLoad, type Replay } from "../hooks";
import { CorridorTwin } from "../components/CorridorTwin";
import { bucket, useRider } from "../rider";
import { RunPanel } from "../components/RunPanel";
import { StationBoard } from "../components/StationBoard";
import { HoldPanel } from "../components/HoldPanel";
import { ErrorNote, PanelBoundary } from "../components/bits";
import { istDate } from "../lib/time";

export type Detail = { kind: "run"; id: string } | { kind: "station"; code: string } | null;

/** Bumps every `ms` of wall time (slow fallback poll). */
export function useWallTick(ms: number): number {
  const [n, setN] = useState(0);
  useEffect(() => {
    const id = setInterval(() => setN((x) => x + 1), ms);
    return () => clearInterval(id);
  }, [ms]);
  return n;
}

interface Props {
  info: ReplayInfo;
  replay: Replay;
  /** Debounced stream change counters (one refresh per burst of SSE events). */
  version: number;
  runVersions: Record<string, number>;
  detail: Detail;
  onDetail: (d: Detail) => void;
}

export function CorridorView({ info, replay, version, runVersions, detail, onDetail: setDetail }: Props) {
  const api = useApi();
  const rider = useRider();
  const codes = info.corridor.map((c) => c.station);
  const stations = rider.stations;
  // Data follows the clock at most once a second of wall time, and immediately on change events.
  const atT = rider.at;
  // Crowd overlay: reloads on `crowd.report` SSE events (crowdVersion) and our own reports; a slow
  // fallback poll (2 min wall, or a 30-min jump of the replay clock) covers a dropped stream.
  const at30 = bucket(atT, 30);
  const slow = useWallTick(120_000);
  const crowd = useLoad(
    rider.sessionId ? (s) => api.crowdReports(rider.sessionId, codes, s) : null,
    [api, rider.sessionId, codes.join(","), rider.crowdVersion, at30, slow],
  );
  const runs = useLoad((s) => api.corridorRuns(codes, atT, s), [api, atT, version]);
  const serviceDate = istDate(atT);

  const runList = runs.data ?? [];
  const selectedRun = detail?.kind === "run" ? detail.id : null;
  const selectedStation = detail?.kind === "station" ? detail.code : null;

  return (
    <>
      <section className="twin-wrap" aria-labelledby="twin-h">
        <div className="twin-head">
          <h1 id="twin-h">Vijayawada corridor</h1>
          <p className="muted">
            {runList.length} trains on the line. Select a train for its stops, or a station for its arrivals.
          </p>
        </div>
        {runs.error && <ErrorNote error={`Could not load trains: ${runs.error}`} />}
        <CorridorTwin
          stations={stations}
          runs={runList}
          serviceDate={serviceDate}
          selectedRun={selectedRun}
          selectedStation={selectedStation}
          onSelectRun={(id) => setDetail({ kind: "run", id })}
          onSelectStation={(code) => setDetail({ kind: "station", code })}
          crowd={crowd.data ?? []}
        />
      </section>

      <div className="lower">
        <div className="detail">
          <PanelBoundary resetKey={detail ? JSON.stringify(detail) : null}>
          {detail?.kind === "run" && (
            <RunPanel
              runId={detail.id}
              at={atT}
              runVersion={runVersions[detail.id] ?? 0}
              onClose={() => setDetail(null)}
            />
          )}
          {detail?.kind === "station" && (
            <StationBoard
              station={stations.find((s) => s.station === detail.code) ?? { station: detail.code, offset_min: 0 }}
              at={atT}
              version={version}
              serviceDate={serviceDate}
              onSelectRun={(id) => setDetail({ kind: "run", id })}
              onClose={() => setDetail(null)}
            />
          )}
          {!detail && (
            <div className="panel empty">
              <h2>Nothing selected</h2>
              <p className="muted">
                Pick a train marker on the line to see every stop with its scheduled time, the carry-forward estimate, the model ETA and
                its 80% window. Pick a station code for its arrivals board.
              </p>
              {replay.stream.recent.length > 0 && (
                <>
                  <h3>Latest updates</h3>
                  <ul className="updates">
                    {replay.stream.recent.slice(0, 5).map((e, i) => (
                      <li key={`${e.at}-${i}`}>
                        {e.run_id ? (
                          <button type="button" className="link" onClick={() => setDetail({ kind: "run", id: e.run_id! })}>
                            {e.run_id.split(":")[0]}
                          </button>
                        ) : null}{" "}
                        {e.type === "forecast.revised"
                          ? "forecast revised"
                          : e.type === "freshness.changed"
                            ? `data now ${String(e.payload?.to ?? "").toLowerCase()}`
                            : e.type === "run.status"
                              ? "status changed"
                              : "new report"}
                      </li>
                    ))}
                  </ul>
                </>
              )}
            </div>
          )}
          </PanelBoundary>
        </div>
        <PanelBoundary>
        <HoldPanel runs={runList} stations={stations} at={atT} serviceDate={serviceDate} defaultRun={selectedRun} />
        </PanelBoundary>
      </div>
    </>
  );
}
