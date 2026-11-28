import { useCallback, useEffect, useMemo, useReducer, useState, type ReactNode } from "react";
import type { Api } from "./api/client";
import { chooseApi } from "./api/client";
import { ApiContext, useLoad, useReplay, useThrottled } from "./hooks";
import type { ReplayInfo, StreamEvent, SubscriptionRequest } from "./types";
import { ATTRIBUTION } from "./types";
import { CorridorView } from "./views/CorridorView";
import { ScoreboardView } from "./views/ScoreboardView";
import { ConnectionsView } from "./views/ConnectionsView";
import { ErrorNote } from "./components/bits";
import { ReplayBar } from "./components/ReplayBar";
import { AlertBell, Toasts } from "./components/Alerts";
import { ChatDrawer } from "./components/ChatDrawer";
import { alertFromStream, alertsReducer, initialAlerts } from "./lib/alerts";
import { istDate } from "./lib/time";
import { RiderContext, type RiderCtx } from "./rider";

type Route = "corridor" | "connections" | "scoreboard";
type Theme = "system" | "light" | "dark";

const routeFromHash = (): Route =>
  location.hash.startsWith("#/scoreboard") ? "scoreboard" : location.hash.startsWith("#/connections") ? "connections" : "corridor";

const TITLES: Record<Route, string> = {
  corridor: "Corridor replay · Rail ETA",
  connections: "Connections · Rail ETA",
  scoreboard: "Scoreboard · Rail ETA",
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

function Header(props: { route: Route; theme: Theme; onTheme: () => void; mock: boolean; children?: ReactNode }) {
  const { route, theme, onTheme, mock, children } = props;
  return (
    <header className="topbar">
      <a className="brand" href="#/">
        <svg width="26" height="26" viewBox="0 0 26 26" aria-hidden="true">
          <line x1="2" y1="9" x2="24" y2="9" stroke="currentColor" strokeWidth="2" />
          <line x1="2" y1="17" x2="24" y2="17" stroke="currentColor" strokeWidth="2" />
          <path d="M6 5h8l4 4-4 4H6z" fill="var(--signal)" />
        </svg>
        Rail ETA
      </a>
      <nav aria-label="Pages">
        <a href="#/" aria-current={route === "corridor" ? "page" : undefined}>
          Corridor
        </a>
        <a href="#/connections" aria-current={route === "connections" ? "page" : undefined}>
          Connections
        </a>
        <a href="#/scoreboard" aria-current={route === "scoreboard" ? "page" : undefined}>
          Scoreboard
        </a>
      </nav>
      <div className="topbar-end">
        {mock && (
          <span className="mock-flag" title="The API did not answer, or VITE_MOCK=1. Showing built-in sample data.">
            Mock data
          </span>
        )}
        {children}
        <button type="button" className="btn btn-quiet" onClick={onTheme} aria-label={`Theme: ${theme}. Switch to ${nextTheme[theme]}`}>
          Theme: {theme}
        </button>
      </div>
    </header>
  );
}

function Footer() {
  return (
    <footer className="foot">
      <p>
        Data: {ATTRIBUTION}. Positions between reports are estimated, not GPS. Model explanations describe the estimate, not confirmed
        causes. Passenger reports are not official.
      </p>
    </footer>
  );
}

export function App() {
  const [api, setApi] = useState<Api | null>(null);
  const [info, setInfo] = useState<ReplayInfo | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [route, setRoute] = useState<Route>(routeFromHash);
  const [theme, setTheme] = useState<Theme>(readTheme);

  useEffect(() => {
    const onHash = () => setRoute(routeFromHash());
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
        const i = await a.info();
        if (live) setInfo(i);
      })
      .catch((e: unknown) => live && setError(e instanceof Error ? e.message : String(e)));
    return () => {
      live = false;
    };
  }, [attempt]);

  useEffect(() => {
    document.title = TITLES[route];
  }, [route]);

  const onTheme = () => setTheme(nextTheme[theme]);

  if (api && info) {
    return (
      <ApiContext.Provider value={api}>
        <LiveRoot api={api} info={info} route={route} theme={theme} onTheme={onTheme} />
      </ApiContext.Provider>
    );
  }

  return (
    <ApiContext.Provider value={api}>
      <a className="skip" href="#main">
        Skip to content
      </a>
      <Header route={route} theme={theme} onTheme={onTheme} mock={!!api?.mock} />
      <main id="main" tabIndex={-1}>
        {error && <ErrorNote error={`Could not reach the Rail ETA API: ${error}`} onRetry={() => setAttempt((a) => a + 1)} />}
        {!error && (!api || route !== "scoreboard") && <p className="muted loading">Connecting…</p>}
        {api && route === "scoreboard" && <ScoreboardView />}
      </main>
      <Footer />
    </ApiContext.Provider>
  );
}

/** Everything that lives on the replay session: clock, stream, alerts, chat. Survives tab changes. */
function LiveRoot(props: { api: Api; info: ReplayInfo; route: Route; theme: Theme; onTheme: () => void }) {
  const { api, info, route, theme, onTheme } = props;
  const codes = info.corridor.map((c) => c.station);
  const corridor = useLoad(() => api.corridor(codes), [api, codes.join(",")]);
  const stations = corridor.data?.length ? corridor.data : info.corridor;
  const [alerts, dispatchAlerts] = useReducer(alertsReducer, initialAlerts);
  const onEvent = useCallback((ev: StreamEvent) => {
    const a = alertFromStream(ev);
    if (a) dispatchAlerts({ kind: "event", alert: a });
  }, []);
  const replay = useReplay(api, info, codes, onEvent);
  const at = replay.at ?? info.default_start;
  const atT = useThrottled(at, 1000);
  const sessionId = replay.session?.session_id ?? null;
  const [crowdLocal, setCrowdLocal] = useState(0);
  const [chat, setChat] = useState<{ open: boolean; prefill: string }>({ open: false, prefill: "" });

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
      serviceDate: istDate(info.default_start),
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
    [sessionId, atT, info.default_start, stations, alerts, subscribe, unsubscribe, dismissToast, markRead, replay.stream.crowdVersion, crowdLocal, crowdChanged, openChat],
  );

  return (
    <RiderContext.Provider value={ctx}>
      <a className="skip" href="#main">
        Skip to content
      </a>
      <Header route={route} theme={theme} onTheme={onTheme} mock={api.mock}>
        <button type="button" className="btn btn-quiet" onClick={() => openChat()} aria-haspopup="dialog" aria-label="Ask about a train">
          Ask<span className="ask-long"> about a train</span>
        </button>
        <AlertBell />
      </Header>
      <main id="main" tabIndex={-1}>
        {replay.sessionError && <ErrorNote error={`Replay session problem: ${replay.sessionError}`} onRetry={replay.retry} />}
        {route !== "scoreboard" && (
          <ReplayBar
            at={at}
            paused={replay.session?.paused ?? false}
            speed={replay.session?.speed ?? 60}
            conn={replay.stream.conn}
            mock={api.mock}
            onPaused={replay.setPaused}
            onSpeed={replay.setSpeed}
            onSeek={replay.seek}
          />
        )}
        {route === "corridor" && <CorridorView info={info} replay={replay} />}
        {route === "connections" && <ConnectionsView version={replay.stream.version} />}
        {route === "scoreboard" && <ScoreboardView />}
      </main>
      <Toasts />
      {chat.open && <ChatDrawer prefill={chat.prefill} onClose={() => setChat({ open: false, prefill: "" })} />}
      <Footer />
    </RiderContext.Provider>
  );
}
