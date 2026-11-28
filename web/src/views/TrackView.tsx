import { forwardRef } from "react";
import type { ReplayInfo, RunSummary } from "../types";
import { useApi, useLoad } from "../hooks";
import { useRider } from "../rider";
import { useStationNames } from "../stationNames";
import { useMode } from "../mode";
import { formatDelay, formatIST, istDate } from "../lib/time";
import { tierStyle } from "../lib/tier";
import { ErrorNote, PanelBoundary, TierGlyph } from "../components/bits";
import { RunPanel } from "../components/RunPanel";
import { TrainFinder } from "../components/TrainFinder";
import type { Detail } from "./CorridorView";

interface Props {
  info: ReplayInfo;
  version: number;
  runVersions: Record<string, number>;
  detail: Detail;
  onDetail: (d: Detail) => void;
  /** IST day the replay (or, in LIVE mode, today) is on: the lookup day. */
  day: string;
  onFind: (no: string, day: string, progress?: (text: string) => void) => Promise<string | null>;
}

/** Track: find your train first, then pick the stop you care about. */
export const TrackView = forwardRef<HTMLInputElement, Props>(function TrackView({ info, version, runVersions, detail, onDetail, day, onFind }, searchRef) {
  const api = useApi();
  const rider = useRider();
  const nameOf = useStationNames();
  const { live } = useMode();
  const codes = info.corridor.map((c) => c.station);
  const atT = rider.at;
  const runs = useLoad((s) => api.corridorRuns(codes, atT, s), [api, atT, version]);
  const runList = runs.data ?? [];
  const runId = detail?.kind === "run" ? detail.id : null;
  const serviceDate = istDate(atT);

  return (
    <div className={`track${runId ? " has-run" : ""}`}>
      <section className="track-find" aria-labelledby="find-h">
        <h1 id="find-h">Find a train</h1>
        <TrainFinder ref={searchRef} day={day} onFind={onFind} live={live} />
        <h2 className="list-h">On the line now</h2>
        {runs.error && <ErrorNote error={`Could not load trains: ${runs.error}`} />}
        {!runs.data && !runs.error && <p className="muted small pending">Loading trains…</p>}
        {runs.data && runList.length === 0 && <p className="muted small">No trains right now.</p>}
        {runList.length > 0 && (
          <ul className="run-list">
            {runList.map((r) => (
              <li key={r.run_id}>
                <RunRow r={r} selected={r.run_id === runId} serviceDate={serviceDate} nameOf={nameOf} onSelect={() => onDetail({ kind: "run", id: r.run_id })} />
              </li>
            ))}
          </ul>
        )}
      </section>

      <div className="track-train">
        <PanelBoundary resetKey={runId}>
          {runId ? (
            <RunPanel
              runId={runId}
              at={atT}
              runVersion={runVersions[runId] ?? 0}
              summary={runList.find((r) => r.run_id === runId) ?? null}
              onClose={() => onDetail(null)}
            />
          ) : (
            <div className="panel empty track-empty">
              <p className="muted">Pick a train to see when it arrives.</p>
            </div>
          )}
        </PanelBoundary>
      </div>
    </div>
  );
});

function RunRow({ r, selected, serviceDate, nameOf, onSelect }: { r: RunSummary; selected: boolean; serviceDate: string; nameOf: (c: string) => string; onSelect: () => void }) {
  const where = r.to_station ? `${nameOf(r.from_station)} → ${nameOf(r.to_station)}` : `At ${nameOf(r.from_station)}`;
  const ts = tierStyle(r.tier);
  return (
    <button type="button" className="run-row" aria-pressed={selected} onClick={onSelect}>
      <span className="run-row-no num">{r.train_no}</span>
      <span className="run-row-main">
        <span className="run-row-where">{where}</span>
        <span className="muted small">{ts.hasEta ? formatDelay(r.delay_min) : ts.label}</span>
      </span>
      <span className="run-row-eta num" title={ts.meaning}>
        <TierGlyph tier={r.tier} delay={r.delay_min} size={10} />
        {r.next_eta && r.to_station ? formatIST(r.next_eta, serviceDate) : ""}
      </span>
    </button>
  );
}
