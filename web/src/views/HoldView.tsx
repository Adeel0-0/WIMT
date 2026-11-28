import type { ReplayInfo } from "../types";
import { useApi, useLoad } from "../hooks";
import { useRider } from "../rider";
import { istDate } from "../lib/time";
import { ErrorNote, PanelBoundary } from "../components/bits";
import { HoldPanel } from "../components/HoldPanel";
import type { Detail } from "./CorridorView";

/** Tools → Hold simulator: the existing what-if hold propagation, on the corridor's current trains. */
export function HoldView({ info, version, detail }: { info: ReplayInfo; version: number; detail: Detail }) {
  const api = useApi();
  const rider = useRider();
  const codes = info.corridor.map((c) => c.station);
  const atT = rider.at;
  const runs = useLoad((s) => api.corridorRuns(codes, atT, s), [api, atT, version]);
  return (
    <div className="tool-page">
      {runs.error && <ErrorNote error={`Could not load trains: ${runs.error}`} />}
      {!runs.data && !runs.error && <p className="muted pending">Loading trains…</p>}
      <PanelBoundary>
        <HoldPanel
          runs={runs.data ?? []}
          stations={rider.stations}
          at={atT}
          serviceDate={istDate(atT)}
          defaultRun={detail?.kind === "run" ? detail.id : null}
        />
      </PanelBoundary>
    </div>
  );
}
