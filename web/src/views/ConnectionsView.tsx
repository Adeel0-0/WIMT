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
        <p>
          Will you make your change of train? The check lines up the arrival window of your train, the time you need to change, and the
          departure window of the onward train. A percentage appears only when the same two trains have met at that station on past
          days; otherwise you get the margins and a label.
        </p>
      </header>
      {runs.error && <ErrorNote error={`Could not load trains: ${runs.error}`} />}
      <article className="panel">
        <PanelBoundary>
          <ConnectionCard runs={runs.data ?? []} heading="Check a connection" />
        </PanelBoundary>
      </article>
    </div>
  );
}
