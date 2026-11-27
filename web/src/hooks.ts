import { createContext, useCallback, useContext, useEffect, useReducer, useRef, useState } from "react";
import type { Api } from "./api/client";
import type { ReplayInfo, ReplaySession, StreamEvent, StreamEventType } from "./types";
import { STREAM_EVENT_TYPES } from "./types";
import { initialStream, parseStreamData, streamReducer } from "./lib/stream";

export const ApiContext = createContext<Api | null>(null);
export function useApi(): Api {
  const api = useContext(ApiContext);
  if (!api) throw new Error("ApiContext missing");
  return api;
}

/** Emit `value` at most once per `ms` of wall time (trailing edge included). */
export function useThrottled<T>(value: T, ms: number): T {
  const [out, setOut] = useState(value);
  const last = useRef(0);
  useEffect(() => {
    const wait = Math.max(0, last.current + ms - Date.now());
    const id = setTimeout(() => {
      last.current = Date.now();
      setOut(value);
    }, wait);
    return () => clearTimeout(id);
  }, [value, ms]);
  return out;
}

/** Emit `value` once it has been stable for `ms` (collapses bursts of SSE change events). */
export function useDebounced<T>(value: T, ms: number): T {
  const [out, setOut] = useState(value);
  useEffect(() => {
    const id = setTimeout(() => setOut(value), ms);
    return () => clearTimeout(id);
  }, [value, ms]);
  return out;
}

export interface Loadable<T> {
  data: T | null;
  error: string | null;
  loading: boolean;
}

/**
 * Fetch with abort-on-change. `deps` decide when to reload; stale data stays visible while
 * the next request is in flight so the twin does not flicker during playback.
 */
export function useLoad<T>(fn: ((signal: AbortSignal) => Promise<T>) | null, deps: unknown[]): Loadable<T> {
  const [state, setState] = useState<Loadable<T>>({ data: null, error: null, loading: false });
  useEffect(() => {
    if (!fn) {
      setState({ data: null, error: null, loading: false });
      return;
    }
    const ctrl = new AbortController();
    setState((s) => ({ ...s, loading: true }));
    fn(ctrl.signal).then(
      (data) => !ctrl.signal.aborted && setState({ data, error: null, loading: false }),
      (e: unknown) => {
        if (ctrl.signal.aborted) return;
        setState((s) => ({ ...s, error: e instanceof Error ? e.message : String(e), loading: false }));
      },
    );
    return () => ctrl.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  return state;
}

export const SPEEDS = [1, 10, 60, 300] as const;

export interface ReplayStart {
  start: string;
  speed: number;
  paused: boolean;
}

/**
 * `onEvent` sees every parsed stream event (used for `alert` toasts); it may change between renders.
 * `initial` (from URL parameters) sets the session's start time, speed and paused state.
 */
export function useReplay(
  api: Api,
  info: ReplayInfo | null,
  stations: string[],
  onEvent?: (ev: StreamEvent) => void,
  initial?: ReplayStart,
) {
  const initialRef = useRef(initial);
  const onEventRef = useRef(onEvent);
  onEventRef.current = onEvent;
  const [session, setSession] = useState<ReplaySession | null>(null);
  const [sessionError, setSessionError] = useState<string | null>(null);
  const [stream, dispatch] = useReducer(streamReducer, initialStream);
  const [attempt, setAttempt] = useState(0);
  const stationKey = stations.join(",");

  useEffect(() => {
    if (!info) return;
    let live = true;
    setSessionError(null);
    const init = initialRef.current;
    api.createSession(init?.start ?? info.default_start, init?.speed ?? 60, init?.paused ?? false).then(
      (s) => live && setSession(s),
      (e: unknown) => live && setSessionError(e instanceof Error ? e.message : String(e)),
    );
    return () => {
      live = false;
    };
  }, [api, info, attempt]);

  const sessionId = session?.session_id ?? null;
  useEffect(() => {
    if (!sessionId) return;
    dispatch({ kind: "connect" });
    const src = api.stream(sessionId, stationKey.split(","));
    src.onopen = () => dispatch({ kind: "open" });
    src.onerror = () => dispatch({ kind: "error" });
    const handler = (type: StreamEventType) => (e: MessageEvent) => {
      const ev = parseStreamData(type, String(e.data));
      if (ev) {
        dispatch({ kind: "event", event: ev });
        onEventRef.current?.(ev);
      }
    };
    STREAM_EVENT_TYPES.forEach((t) => src.addEventListener(t, handler(t)));
    return () => {
      src.close();
      dispatch({ kind: "close" });
    };
  }, [api, sessionId, stationKey]);

  const patch = useCallback(
    async (p: { at?: string; speed?: number; paused?: boolean }) => {
      if (!sessionId) return;
      // optimistic: reflect the change immediately
      setSession((s) => (s ? { ...s, ...p } : s));
      if (p.at) dispatch({ kind: "event", event: { type: "clock", at: p.at } });
      try {
        const s = await api.patchSession(sessionId, p);
        setSession(s);
        if (p.at) dispatch({ kind: "event", event: { type: "clock", at: s.at } });
      } catch (e) {
        setSessionError(e instanceof Error ? e.message : String(e));
      }
    },
    [api, sessionId],
  );

  return {
    session,
    sessionError,
    retry: () => setAttempt((a) => a + 1),
    stream,
    at: stream.at ?? session?.at ?? initialRef.current?.start ?? info?.default_start ?? null,
    setPaused: (paused: boolean) => patch({ paused }),
    setSpeed: (speed: number) => patch({ speed }),
    seek: (at: string) => patch({ at }),
  };
}

export type Replay = ReturnType<typeof useReplay>;
