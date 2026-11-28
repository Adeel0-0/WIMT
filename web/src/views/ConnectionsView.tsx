import { useApi, useLoad } from "../hooks";
import { useRider } from "../rider";
import { ConnectionCard } from "../components/Connection";
import { ErrorNote, PanelBoundary } from "../components/bits";

/** Connections tab: pick any running train, a station ahead of it, and an onward train. */
export function ConnectionsView({ version }: { version: number }) {
  const api = useApi();
  const { at, stations } = useRider();
  const codes = stations.map((s) => s.station);
  const runs = useLoad((s) => api.corridorRuns(codes, at, s), [api, codes.join(","), at, version]);

  return (
    <div className="connections">
      <header className="sb-head">
        <h1>Connections</h1>
        <p className="muted">Will you make your change of train?</p>
      </header>
      {runs.error && <ErrorNote error={`Could not load trains: ${runs.error}`} />}
      <article className="panel">
        <PanelBoundary>
          <ConnectionCard runs={runs.data ?? []} heading="" />
        </PanelBoundary>
      </article>
    </div>
  );
}
