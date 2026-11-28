// Station names for rider-facing copy. Names come from the existing geo route (the same request the
// map makes, so the client cache answers it); the station code is always the fallback.
import { useCallback } from "react";
import { useApi, useLoad } from "./hooks";
import { useRider } from "./rider";

export type NameOf = (code: string) => string;

export function useStationNames(): NameOf {
  const api = useApi();
  const { stations } = useRider();
  const codes = stations.map((s) => s.station);
  const key = codes.join(",");
  const geo = useLoad((s) => api.geoStations(codes, s), [api, key]);
  const data = geo.data;
  return useCallback(
    (code: string) => {
      const n = data?.find((g) => g.station === code)?.name;
      return n ? n : code;
    },
    [data],
  );
}
