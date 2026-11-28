import { Suspense, lazy, useCallback, useEffect, useMemo, useReducer, useRef, useState, type ReactNode } from "react";
import type { Api } from "./api/client";
import { chooseApi } from "./api/client";
import { ApiContext, useDebounced, useLoad, useReplay, useThrottled, type ReplayStart } from "./hooks";
import { ApiError } from "./api/client";
import type { ModeInfo, ReplayInfo, StreamEvent, SubscriptionRequest } from "./types";
import { ATTRIBUTION, LIVE_ATTRIBUTION } from "./types";
import { CorridorView, type Detail } from "./views/CorridorView";
import { ScoreboardView } from "./views/ScoreboardView";
import { ConnectionsView } from "./views/ConnectionsView";
import { TrackView } from "./views/TrackView";
import { HoldView } from "./views/HoldView";
import { ErrorNote } from "./components/bits";
import { SessionBar } from "./components/SessionBar";
import { ModeContext, modeCtx, useMode } from "./mode";
import { goLiveHref, liveFetchMessage, liveHomeHref, localLiveAvailable, replayMode, sourceLabel } from "./lib/live";
import { AlertBell, Toasts } from "./components/Alerts";
import { ChatDrawer } from "./components/ChatDrawer";
import { alertFromStream, alertsReducer, initialAlerts } from "./lib/alerts";
import { istDate } from "./lib/time";
import { RiderContext, type RiderCtx } from "./rider";
import { dayRange, istParts, parseUrlState, serialiseUrlState, startFromUrl } from "./lib/urlState";
import { routeOf, type Route } from "./lib/route";

const MapView = lazy(() => import("./views/MapView"));

type Theme = "system" | "light" | "dark";

const routeFromHash = (): Route => routeOf(location.hash);

const TITLES: Record<Route, string> = {
  track: "Track a train · WIMT",
  line: "Corridor line · Explore · WIMT",
  map: "Map · Explore · WIMT",
  connections: "Connections · WIMT",
  hold: "Hold simulator · Tools · WIMT",
  scoreboard: "Model performance · Tools · WIMT",
};

function readTheme(): Theme {
  try {
    const t = localStorage.getItem("rail-eta-theme");
    return t === "light" || t === "dark" ? t : "system";
  } catch {
    return "system";
  }
}

const nextTheme: Record<Theme, Theme> = { system: "light", light: "dark", dark: "system" };
const THEME_TEXT: Record<Theme, string> = { system: "System", light: "Light", dark: "Dark" };

function Header(props: { route: Route; theme: Theme; onTheme: () => void; mock: boolean; onFind: () => void; children?: ReactNode }) {
  const { route, theme, onTheme, mock, onFind, children } = props;
  const cur = (on: boolean) => (on ? "page" : undefined);
  return (
    <header className="topbar">
      <a className="brand" href="#/">
        WIMT
      </a>
      <button type="button" className="btn find-btn" onClick={onFind}>
        <svg width="15" height="15" viewBox="0 0 16 16" aria-hidden="true">
          <circle cx="7" cy="7" r="4.6" fill="none" stroke="currentColor" strokeWidth="1.8" />
          <path d="M10.4 10.4 14 14" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
        </svg>
        Find a train
      </button>
      <nav aria-label="Main" className="mainnav">
        <a href="#/" aria-current={cur(route === "track")}>
          Track
        </a>
        <a href="#/line" aria-current={cur(route === "line" || route === "map")}>
          Explore
        </a>
        <a href="#/connections" aria-current={cur(route === "connections")}>
          Connections
        </a>
        <a href="#/hold" aria-current={cur(route === "hold" || route === "scoreboard")}>
          Tools
        </a>
      </nav>
      <div className="topbar-end">
        {mock && (
          <span className="mock-flag" title="The API did not answer, or VITE_MOCK=1. Showing built-in sample data.">
            Sample data
          </span>
        )}
        {children}
        <button type="button" className="btn btn-quiet theme-btn" onClick={onTheme} aria-label={`Theme: ${theme}. Switch to ${nextTheme[theme]}`}>
          <svg width="15" height="15" viewBox="0 0 16 16" aria-hidden="true">
            <circle cx="8" cy="8" r="6" fill="none" stroke="currentColor" strokeWidth="1.6" />
            <path d="M8 2a6 6 0 0 1 0 12z" fill="currentColor" />
          </svg>
          <span className="theme-text">{THEME_TEXT[theme]}</span>
        </button>
      </div>
    </header>
  );
}

/** Second-level navigation for Explore (line/map) and Tools (hold/model performance). */
function SubNav({ label, items, route }: { label: string; items: { href: string; route: Route; text: string }[]; route: Route }) {
  return (
    <nav aria-label={label} className="subnav">
      {items.map((i) => (
        <a key={i.href} href={i.href} aria-current={route === i.route ? "page" : undefined}>
          {i.text}
        </a>
      ))}
    </nav>
  );
}
const EXPLORE: { href: string; route: Route; text: string }[] = [
  { href: "#/line", route: "line", text: "Line" },
  { href: "#/map", route: "map", text: "Map" },
];
const TOOLS: { href: string; route: Route; text: string }[] = [
  { href: "#/hold", route: "hold", text: "Hold simulator" },
  { href: "#/scoreboard", route: "scoreboard", text: "Model performance" },
];

export function Footer() {
  const { live, info } = useMode();
  if (live) {
    const src = sourceLabel(info.source);
    return (
      <footer className="foot">
        <p>
          Live data: {src === "RailRadar" ? LIVE_ATTRIBUTION : src}. History and model scoring: {ATTRIBUTION}. Positions between reports
          are estimated from the last report and the timetable. Model explanations describe the estimate, not confirmed causes. Passenger
          reports are not official.
        </p>
      </footer>
    );
  }
  return (
    <footer className="foot">
      <p>
        Data: {ATTRIBUTION}. Positions between reports are estimated, not GPS. Model explanations describe the estimate, not confirmed
        causes. Passenger reports are not official.
      </p>
    </footer>
  );
}

/** Mode from /mode plus the server-minus-browser clock offset (ms) measured when it arrived. */
interface ModeState {
  info: ModeInfo;
  skewMs: number;
}
const skewOf = (m: ModeInfo): number => {
  const t = Date.parse(m.now);
  // ignore tiny offsets (network latency) and nonsense
  const d = Number.isNaN(t) ? 0 : t - Date.now();
  return Math.abs(d) < 1500 ? 0 : d;
};

export function App() {
  const [api, setApi] = useState<Api | null>(null);
  const [info, setInfo] = useState<ReplayInfo | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [route, setRoute] = useState<Route>(routeFromHash);
  const [theme, setTheme] = useState<Theme>(readTheme);
  const [mode, setMode] = useState<ModeState | null>(null);

  useEffect(() => {
    // In-page anchors such as the skip link ("#main") are not routes: keep the current page.
    const onHash = () => {
      if (location.hash === "" || location.hash.startsWith("#/")) setRoute(routeFromHash());
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  useEffect(() => {
    const root = document.documentElement;
    if (theme === "system") root.removeAttribute("data-theme");
    else root.setAttribute("data-theme", theme);
    try {
      localStorage.setItem("rail-eta-theme", theme);
    } catch {
      /* storage unavailable */
    }
  }, [theme]);

  useEffect(() => {
    let live = true;
    setError(null);
    chooseApi()
      .then(async (a) => {
        if (!live) return;
        setApi(a);
        // /mode first: a live server needs a wall-clock session; an older server has no /mode (replay).
        const m = await a.mode();
        if (!live) return;
        const home = liveHomeHref(m, new URL(location.href), a.mock);
        if (home && (m.live_url || await localLiveAvailable(home))) {
          if (live) location.replace(home);
          return;
        }
        if (!live) return;
        setMode({ info: m, skewMs: skewOf(m) });
        const i = await a.info();
        if (live) setInfo(i);
      })
      .catch((e: unknown) => live && setError(e instanceof Error ? e.message : String(e)));
    return () => {
      live = false;
    };
  }, [attempt]);

  // In LIVE mode refresh /mode once a minute (budget, key, calibration note). The mode itself never flips mid-page.
  const isLive = mode?.info.mode === "live";
  useEffect(() => {
    if (!api || !isLive) return;
    const id = setInterval(() => {
      api.mode().then(
        (m) => m.mode === "live" && setMode({ info: m, skewMs: skewOf(m) }),
        () => undefined,
      );
    }, 60_000);
    return () => clearInterval(id);
  }, [api, isLive]);

  useEffect(() => {
    document.title = isLive ? TITLES[route].replace(" · WIMT", " · Live · WIMT") : TITLES[route];
  }, [route, isLive]);
  const mctx = useMemo(() => modeCtx(mode?.info ?? replayMode()), [mode?.info]);

  const onTheme = () => setTheme(nextTheme[theme]);

  if (api && info && mode) {
    return (
      <ApiContext.Provider value={api}>
        <ModeContext.Provider value={mctx}>
          <LiveRoot api={api} info={info} route={route} theme={theme} onTheme={onTheme} mode={mode} />
        </ModeContext.Provider>
      </ApiContext.Provider>
    );
  }

  return (
    <ApiContext.Provider value={api}>
      <ModeContext.Provider value={mctx}>
      <a className="skip" href="#main">
        Skip to content
      </a>
      <Header route={route} theme={theme} onTheme={onTheme} mock={!!api?.mock} onFind={() => (location.hash = "#/")} />
      <main id="main" tabIndex={-1}>
        {error && <ErrorNote error={`Could not reach the WIMT API: ${error}`} onRetry={() => setAttempt((a) => a + 1)} />}
        {!error && (!api || route !== "scoreboard") && (
          <p className="muted loading">{!mode ? "Connecting…" : isLive ? "Connecting to live data…" : "Connecting to the replay…"}</p>
        )}
        {api && route === "scoreboard" && (
          <>
            <SubNav label="Tools" items={TOOLS} route={route} />
            <ScoreboardView />
          </>
        )}
      </main>
      <Footer />
      </ModeContext.Provider>
    </ApiContext.Provider>
  );
}

/** Everything that lives on the replay session: clock, stream, alerts, chat. Survives tab changes. */
function LiveRoot(props: { api: Api; info: ReplayInfo; route: Route; theme: Theme; onTheme: () => void; mode: ModeState }) {
  const { api, info, route, theme, onTheme, mode } = props;
  const isLive = mode.info.mode === "live";
  const codes = info.corridor.map((c) => c.station);
  // URL parameters (?day=&t=&paused=&speed=&train=) are read once, when the page loads.
  // In LIVE mode only ?train= applies: the session follows the wall clock (the server rejects seeking).
  const [urlState] = useState(() => parseUrlState(location.search));
  const [initial] = useState<ReplayStart>(() =>
    isLive
      ? { start: new Date(Date.now() + mode.skewMs).toISOString(), speed: 1, paused: false }
      : {
          start: startFromUrl(urlState, info.first_day, info.last_day, info.default_start),
          speed: urlState.speed ?? 60,
          paused: urlState.paused ?? false,
        },
  );
  const days = useMemo(() => dayRange(info.first_day, info.last_day), [info.first_day, info.last_day]);
  const corridor = useLoad(() => api.corridor(codes), [api, codes.join(",")]);
  const stations = corridor.data?.length ? corridor.data : info.corridor;
  const [alerts, dispatchAlerts] = useReducer(alertsReducer, initialAlerts);
  const onEvent = useCallback((ev: StreamEvent) => {
    const a = alertFromStream(ev);
    if (a) dispatchAlerts({ kind: "event", alert: a });
  }, []);
  const replay = useReplay(api, info, codes, onEvent, initial);
  const at = replay.at ?? initial.start;
  // Live data changes only when the server refreshes (~45 s) and SSE `version` bumps trigger
  // reloads anyway, so live pages re-query every 15 s instead of every second.
  const atT = useThrottled(at, isLive ? 15_000 : 1000);
  const sessionId = replay.session?.session_id ?? null;
  // SSE change events arrive in bursts (one per run per tick): refresh once per burst.
  const version = useDebounced(replay.stream.version, 250);
  const runVersions = useDebounced(replay.stream.runVersions, 250);
  const [detail, setDetail] = useState<Detail>(null);
  const [findNote, setFindNote] = useState<string | null>(null);

  // Only the latest lookup may open a train: an older, slower answer must not replace it.
  const findSeq = useRef(0);
  const findTrain = useCallback(
    async (trainNo: string, day: string, progress?: (text: string) => void): Promise<string | null> => {
      const mine = ++findSeq.current;
      const open = (runId: string) => {
        setDetail({ kind: "run", id: runId });
        const r = routeFromHash();
        if (r !== "track" && r !== "line" && r !== "map") location.hash = "#/";
      };
      try {
        const { run_id } = await api.findRun(trainNo, day);
        if (mine !== findSeq.current) return null;
        open(run_id);
        return null;
      } catch (e) {
        if (mine !== findSeq.current) return null;
        const notFound = (e instanceof ApiError && e.status === 404) || (e instanceof Error && e.message.startsWith("404"));
        if (!notFound) return `Could not search: ${e instanceof Error ? e.message : String(e)}`;
        if (!isLive) return `No run of train ${trainNo} on ${day} in the replay data.`;
      }
      // LIVE: not in our data yet, so ask the server to fetch today's run (counts against the call budget).
      progress?.(`Getting today's live data for ${trainNo}…`);
      try {
        const res = await api.liveFetch(trainNo);
        if (mine !== findSeq.current) return null;
        const msg = liveFetchMessage(res, trainNo);
        if (msg) return msg;
        open(res.run_id!);
        return null;
      } catch {
        if (mine !== findSeq.current) return null;
        return liveFetchMessage({ reason: "error", run_id: null }, trainNo);
      }
    },
    [api, isLive],
  );

  // ?train= opens that run's panel once the session is ready.
  const trainOpened = useRef(false);
  useEffect(() => {
    if (!sessionId || trainOpened.current || !urlState.train) return;
    trainOpened.current = true;
    findTrain(urlState.train, istParts(replay.session?.at ?? initial.start).day).then(setFindNote);
  }, [sessionId, urlState.train, findTrain, replay.session?.at, initial.start]);

  // Keep the URL in step with the replay (replaceState, at most once per wall second via atT).
  const paused = replay.session?.paused ?? initial.paused;
  const speed = replay.session?.speed ?? initial.speed;
  const trainNo = detail?.kind === "run" ? detail.id.split(":")[0] : undefined;
  useEffect(() => {
    if (!sessionId) return;
    const { day, t } = istParts(atT);
    const q = serialiseUrlState(isLive ? { train: trainNo } : { day, t, paused, speed, train: trainNo }, location.search);
    if (q !== location.search) {
      try {
        history.replaceState(history.state, "", `${location.pathname}${q}${location.hash}`);
      } catch {
        /* sandboxed frame: URL sync is a convenience only */
      }
    }
  }, [sessionId, atT, paused, speed, trainNo, isLive]);
  const [crowdLocal, setCrowdLocal] = useState(0);
  const [chat, setChat] = useState<{ open: boolean; prefill: string }>({ open: false, prefill: "" });

  // "Find a train": go to Track and put the cursor in the number field.
  const searchRef = useRef<HTMLInputElement>(null);
  const [focusReq, setFocusReq] = useState(0);
  useEffect(() => {
    if (focusReq && route === "track") searchRef.current?.focus();
  }, [focusReq, route]);
  const goFind = useCallback(() => {
    if (routeFromHash() !== "track") location.hash = "#/";
    setFocusReq((n) => n + 1);
  }, []);
  // Closing a train on Track returns the cursor to the search field.
  const onTrackDetail = useCallback((d: Detail) => {
    setDetail(d);
    if (!d) setFocusReq((n) => n + 1);
  }, []);

  // Existing subscriptions + alert history for this session (SSE brings the live ones).
  useEffect(() => {
    if (!sessionId) return;
    const ctrl = new AbortController();
    dispatchAlerts({ kind: "reset" });
    api.subscriptions(sessionId, ctrl.signal).then(
      (subs) => dispatchAlerts({ kind: "subs", subs }),
      () => undefined,
    );
    api.alerts(sessionId, ctrl.signal).then(
      (items) => dispatchAlerts({ kind: "loaded", items }),
      () => undefined,
    );
    return () => ctrl.abort();
  }, [api, sessionId]);

  const subscribe = useCallback(
    async (req: Omit<SubscriptionRequest, "session">) => {
      const sub = await api.subscribe({ ...req, session: sessionId });
      dispatchAlerts({ kind: "subscribed", sub });
      return sub;
    },
    [api, sessionId],
  );
  const unsubscribe = useCallback(
    async (subId: string) => {
      await api.unsubscribe(subId);
      dispatchAlerts({ kind: "unsubscribed", subId });
    },
    [api],
  );
  const markRead = useCallback(() => dispatchAlerts({ kind: "read" }), []);
  const dismissToast = useCallback((alertId: string) => dispatchAlerts({ kind: "dismiss", alertId }), []);
  const crowdChanged = useCallback(() => setCrowdLocal((n) => n + 1), []);
  const openChat = useCallback((prefill = "") => setChat({ open: true, prefill }), []);

  const ctx: RiderCtx = useMemo(
    () => ({
      sessionId,
      at: atT,
      serviceDate: istDate(atT),
      stations,
      alerts,
      subscribe,
      unsubscribe,
      dismissToast,
      markRead,
      crowdVersion: replay.stream.crowdVersion + crowdLocal,
      crowdChanged,
      openChat,
    }),
    [sessionId, atT, stations, alerts, subscribe, unsubscribe, dismissToast, markRead, replay.stream.crowdVersion, crowdLocal, crowdChanged, openChat],
  );

  return (
    <RiderContext.Provider value={ctx}>
      <a className="skip" href="#main">
        Skip to content
      </a>
      <Header route={route} theme={theme} onTheme={onTheme} mock={api.mock} onFind={goFind}>
        <button type="button" className="btn btn-quiet" onClick={() => openChat()} aria-haspopup="dialog" aria-label="Ask about a train">
          <svg width="15" height="15" viewBox="0 0 16 16" aria-hidden="true">
            <path d="M2.5 3.5h11v7h-6l-3 2.5v-2.5h-2z" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" />
          </svg>
          Ask<span className="ask-long"> about a train</span>
        </button>
        <AlertBell />
      </Header>
      <main id="main" tabIndex={-1}>
        {replay.sessionError && (
          <ErrorNote error={`${isLive ? "Live" : "Replay"} session problem: ${replay.sessionError}`} onRetry={replay.retry} />
        )}
        {route !== "scoreboard" && (
          <SessionBar
            mode={mode.info}
            skewMs={mode.skewMs}
            at={at}
            paused={paused}
            speed={speed}
            conn={replay.stream.conn}
            mock={api.mock}
            onPaused={replay.setPaused}
            onSpeed={replay.setSpeed}
            onSeek={replay.seek}
            days={days}
            liveHref={isLive ? undefined : goLiveHref(mode.info.live_url, new URL(location.href), trainNo, api.mock)}
          />
        )}
        {findNote && route !== "scoreboard" && (
          <p className="find-note" role="status">
            {findNote}{" "}
            <button type="button" className="link" onClick={() => setFindNote(null)}>
              Dismiss
            </button>
          </p>
        )}
        {route === "track" && (
          <TrackView
            ref={searchRef}
            info={info}
            version={version}
            runVersions={runVersions}
            detail={detail}
            onDetail={onTrackDetail}
            day={istParts(atT).day}
            onFind={findTrain}
          />
        )}
        {(route === "line" || route === "map") && (
          <div className="explore-bar">
            <SubNav label="Explore views" items={EXPLORE} route={route} />
            <div className="station-pick">
              <label htmlFor="station-pick">Station arrivals</label>
              <select
                id="station-pick"
                value={detail?.kind === "station" ? detail.code : ""}
                onChange={(e) => setDetail(e.target.value ? { kind: "station", code: e.target.value } : null)}
              >
                <option value="">Choose a station</option>
                {stations.map((s) => (
                  <option key={s.station} value={s.station}>
                    {s.station}
                    {s.is_junction ? " (junction)" : ""}
                  </option>
                ))}
              </select>
            </div>
          </div>
        )}
        {route === "line" && (
          <CorridorView info={info} replay={replay} version={version} runVersions={runVersions} detail={detail} onDetail={setDetail} />
        )}
        {route === "map" && (
          <Suspense fallback={<p className="muted loading">Loading the map…</p>}>
            <MapView info={info} version={version} runVersions={runVersions} detail={detail} onDetail={setDetail} />
          </Suspense>
        )}
        {route === "connections" && <ConnectionsView version={version} />}
        {(route === "hold" || route === "scoreboard") && <SubNav label="Tools" items={TOOLS} route={route} />}
        {route === "hold" && <HoldView info={info} version={version} detail={detail} />}
        {route === "scoreboard" && <ScoreboardView />}
      </main>
      <Toasts />
      {chat.open && <ChatDrawer prefill={chat.prefill} onClose={() => setChat({ open: false, prefill: "" })} />}
      <Footer />
    </RiderContext.Provider>
  );
}
