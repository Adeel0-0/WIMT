"""FastAPI application factory.

    create_app(engine=None)  ->  FastAPI

Engine selection when `engine` is None happens at startup (lifespan), from env:
  TLE_ENGINE=fake (default) | lake | live   and   TLE_LAKE=data/lake
`lake` imports `tle.serve.engine.LakeEngine` lazily, `live` imports `tle.serve.live.LiveEngine`
(Phase 8: wall clock, railradar_live, yesterday+today IST, background refresh every
TLE_LIVE_REFRESH_S seconds, default 45); if that fails the app logs a warning and falls back
to `FakeEngine`, so it always boots. In live mode replay sessions get a wall clock and
seek/pause/speed changes answer 409. TLE_LIVE_COLLECT=1 also starts the RailRadar collector
in-process (tle.live.collector, needs RAILRADAR_API_KEY); without it /live/fetch answers
"no_key"/"error". `/readyz` is 503 until an engine is set.
Static `web/dist` (or TLE_WEB_DIST / `static_dir`) is served at "/" with SPA fallback.

TLE_ENGINE=live+lake serves BOTH apps from one process: the live app at "/" (LiveEngine) and a
second app from `create_app(<replay LakeEngine>)` mounted at "/replay" (API at
/replay/api/v1/..., SPA at /replay/), each with its own SessionManager. Starlette does not run
the lifespans of mounted apps, so the parent's lifespan loads the replay engine (sharing the live
engine's model/issuer/graph/ledger, see LiveEngine.replay_engine) and flushes its ledger. In this
mode /api/v1/mode answers replay_url="/replay/" unless TLE_REPLAY_URL is set, and
/replay/api/v1/mode answers live_url="/" (the replay strip's link back to live).
`create_app(live_engine, replay_engine=...)` does the same with explicit engines (tests).
"""
from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from tle.api.replay import LiveClockError, SessionManager
from tle.api.routes.v1 import router as v1_router
from tle.serve.contract import ServeEngine

log = logging.getLogger("tle.api")
ROOT = Path(__file__).resolve().parents[2]
CORS_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173"]
BOTH = "live+lake"          # TLE_ENGINE value: live at "/", replay mounted at REPLAY_MOUNT
REPLAY_MOUNT = "/replay"


def _env_kind() -> str:
    return (os.environ.get("TLE_ENGINE") or "fake").lower()


def load_engine(kind: str | None = None) -> ServeEngine:
    kind = (kind or _env_kind()).lower()
    if kind in ("live", BOTH):      # BOTH: this is the main ("/") engine; see load_replay_engine
        try:
            from tle.serve.live import LiveEngine  # noqa: PLC0415 — lazy on purpose
            return LiveEngine(Path(os.environ.get("TLE_LAKE", "data/lake")))
        except Exception:  # noqa: BLE001 — any failure falls back so the app still boots
            log.warning("TLE_ENGINE=live but LiveEngine could not be loaded; using FakeEngine",
                        exc_info=True)
    elif kind == "lake":
        try:
            from tle.serve.engine import LakeEngine  # noqa: PLC0415 — lazy on purpose
            engine = LakeEngine(Path(os.environ.get("TLE_LAKE", "data/lake")))
            return engine
        except Exception:  # noqa: BLE001 — any failure falls back so the app still boots
            log.warning("TLE_ENGINE=lake but LakeEngine could not be loaded; using FakeEngine",
                        exc_info=True)
    elif kind != "fake":
        log.warning("unknown TLE_ENGINE=%r; using FakeEngine", kind)
    from tle.serve.fake import FakeEngine
    return FakeEngine()


def load_replay_engine(main: ServeEngine | None = None) -> ServeEngine:
    """The engine for the /replay app in TLE_ENGINE=live+lake. Reuses the live engine's loaded
    model when it has one (no second model load); otherwise loads a LakeEngine; FakeEngine last."""
    lake = Path(os.environ.get("TLE_LAKE", "data/lake"))
    try:
        if callable(getattr(main, "replay_engine", None)):
            return main.replay_engine()
        from tle.serve.engine import LakeEngine  # noqa: PLC0415
        return LakeEngine(lake)
    except Exception:  # noqa: BLE001 — the live app must still boot
        log.warning("replay engine for %s could not be loaded; using FakeEngine", REPLAY_MOUNT,
                    exc_info=True)
    from tle.serve.fake import FakeEngine  # noqa: PLC0415
    return FakeEngine()


def engine_mode(engine) -> str:
    """Return "live" for a LiveEngine; every other engine (LakeEngine, FakeEngine) is "replay"."""
    return "live" if getattr(engine, "mode", "replay") == "live" else "replay"


def _start_live(app: FastAPI) -> None:
    """Live mode: wall-clock sessions, background refresh, optional in-process collector."""
    engine = app.state.engine
    app.state.sessions.live = engine_mode(engine) == "live"
    if not app.state.sessions.live:
        return
    start = getattr(engine, "start_refresh", None)
    if callable(start) and app.state.live_refresh:
        start(float(os.environ.get("TLE_LIVE_REFRESH_S", "45")))
    if os.environ.get("TLE_LIVE_COLLECT") == "1" and app.state.collector is None:
        app.state.collector = _start_collector(engine)


def _start_collector(engine):
    """Start the C35 collector in-process (daemon thread running `Collector.run_forever`).
    Its modules are written by other cards; any import/constructor mismatch is logged and the
    app boots without a collector. Do not also run jobs/collector.py against the same budget."""
    import threading  # noqa: PLC0415

    from tle.live.contract import ENV_KEY, LiveConfig  # noqa: PLC0415

    key = os.environ.get(ENV_KEY)
    if not key:
        log.warning("TLE_LIVE_COLLECT=1 but %s is not set; collector not started", ENV_KEY)
        return None
    try:
        from tle.live.budget import DailyBudget  # noqa: PLC0415
        from tle.live.client import HttpRailRadarClient  # noqa: PLC0415
        from tle.live.collector import Collector  # noqa: PLC0415

        try:
            client = HttpRailRadarClient(api_key=key)
        except TypeError:
            client = HttpRailRadarClient(key)
        config = LiveConfig.from_env()
        state = Path(os.environ.get("TLE_LIVE_BUDGET_STATE", ROOT / "data" / "live" / "budget_state.json"))
        collector = Collector(client, DailyBudget(config, state),
                              Path(getattr(engine, "lake", None) or os.environ.get("TLE_LAKE", "data/lake")),
                              config, secrets=(key,))
        stop = threading.Event()
        collector._api_stop = stop    # used by _stop_live
        threading.Thread(target=collector.run_forever, args=(stop,), name="tle-live-collector",
                         daemon=True).start()
        log.info("live collector started in-process")
        return collector
    except Exception:  # noqa: BLE001
        log.warning("live collector could not be started; continuing without it", exc_info=True)
        return None


def _stop_live(app: FastAPI) -> None:
    stop = getattr(app.state.collector, "_api_stop", None)
    if stop is not None:
        stop.set()
    fn = getattr(app.state.engine, "stop_refresh", None)
    if callable(fn):
        try:
            fn()
        except Exception:  # noqa: BLE001 — never block shutdown
            log.exception("live refresh stop failed")


def create_app(engine: ServeEngine | None = None, *, replay_engine: ServeEngine | None = None,
               static_dir: Path | str | None = None,
               reports_dir: Path | str | None = None, tick_s: float = 1.0,
               heartbeat_s: float = 15.0, live_refresh: bool = True,
               mount_replay: bool | None = None) -> FastAPI:
    """`mount_replay` (default: replay_engine given, or engine None and TLE_ENGINE=live+lake)
    mounts a second, replay-only app at REPLAY_MOUNT."""
    if mount_replay is None:
        mount_replay = replay_engine is not None or (engine is None and _env_kind() == BOTH)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if app.state.engine is None:
            app.state.engine = await run_in_threadpool(load_engine)
            log.info("engine ready: %s", _engine_name(app.state.engine))
        sub = app.state.replay_app
        if sub is not None and sub.state.engine is None:
            sub.state.engine = await run_in_threadpool(load_replay_engine, app.state.engine)
            log.info("replay engine ready at %s: %s", REPLAY_MOUNT, _engine_name(sub.state.engine))
        _start_live(app)
        yield
        _stop_live(app)
        # Persist the write-once forecast ledger (LakeEngine only) on shutdown. The mounted
        # replay engine usually shares the live engine's ledger; flush each ledger once.
        engines = [app.state.engine]
        if sub is not None and sub.state.engine is not None:
            engines.append(sub.state.engine)
        seen: set[int] = set()
        for eng in engines:
            ledger = getattr(getattr(eng, "_base", eng), "ledger", eng)
            if id(ledger) in seen:
                continue
            seen.add(id(ledger))
            flush = getattr(eng, "flush_ledger", None)
            if callable(flush):
                try:
                    n = await run_in_threadpool(flush)
                    log.info("ledger flushed: %s", n)
                except Exception:  # never block shutdown on the ledger
                    log.exception("ledger flush failed")

    app = FastAPI(title="Rail ETA API", version="0.4.0", lifespan=lifespan)
    app.state.engine = engine
    app.state.sessions = SessionManager(live=engine_mode(engine) == "live" if engine else False)
    app.state.collector = None          # in-process live collector (TLE_LIVE_COLLECT=1)
    app.state.live_refresh = live_refresh
    app.state.reports_dir = Path(reports_dir or os.environ.get("TLE_REPORTS", ROOT / "reports"))
    app.state.tick_s, app.state.heartbeat_s = tick_s, heartbeat_s
    app.state.replay_app = None
    app.state.replay_url = None     # /mode's replay_url when TLE_REPLAY_URL is not set
    app.state.live_url = None       # /mode's live_url (set on the mounted /replay app)
    app.add_middleware(CORSMiddleware, allow_origins=CORS_ORIGINS, allow_credentials=False,
                       allow_methods=["*"], allow_headers=["*"])
    app.include_router(v1_router)

    @app.exception_handler(LiveClockError)
    async def _live_clock_conflict(request, exc: LiveClockError):
        return JSONResponse(status_code=409, content={"detail": str(exc)})
    # Phase 5 rider routers (one module per card). Missing modules are skipped so the app
    # always boots while cards are in progress.
    import importlib  # noqa: PLC0415

    for mod in ("connections", "alerts", "chat", "crowd", "geo", "live"):
        try:
            app.include_router(importlib.import_module(f"tle.api.routes.{mod}").router)
        except ModuleNotFoundError as e:
            if e.name != f"tle.api.routes.{mod}":
                raise
            log.info("rider router %s not present yet", mod)

    # Health routes are served both at the root (ops) and under /api/v1 (the web client
    # probes /api/v1/healthz to decide between live and mock mode).
    @app.get("/healthz")
    @app.get("/api/v1/healthz", include_in_schema=False)
    def healthz():
        return {"status": "ok"}

    @app.get("/readyz")
    @app.get("/api/v1/readyz", include_in_schema=False)
    def readyz():
        if app.state.engine is None:
            raise HTTPException(503, "engine not loaded")
        return {"status": "ready", "engine": _engine_name(app.state.engine),
                "mode": engine_mode(app.state.engine), "sessions": len(app.state.sessions)}

    # Prometheus /metrics (C26). Registered before the SPA catch-all so it is not shadowed.
    from tle.api.metrics import install_metrics  # noqa: PLC0415

    install_metrics(app)

    if mount_replay:    # before the SPA catch-all, which would otherwise answer /replay/...
        _mount_replay(app, replay_engine, static_dir=static_dir, reports_dir=reports_dir,
                      tick_s=tick_s, heartbeat_s=heartbeat_s)

    dist = Path(static_dir or os.environ.get("TLE_WEB_DIST", ROOT / "web" / "dist"))
    if dist.is_dir():
        _mount_spa(app, dist.resolve())
    return app


def _mount_replay(app: FastAPI, engine: ServeEngine | None, **kw) -> None:
    sub = create_app(engine, live_refresh=False, mount_replay=False, **kw)
    sub.state.sessions.live = False         # replay: seek / pause / speed allowed
    sub.state.live_url = "/"                # the replay strip links back to the live app
    app.state.replay_app = sub
    app.state.replay_url = REPLAY_MOUNT + "/"

    @app.get(REPLAY_MOUNT, include_in_schema=False)
    def _replay_slash():        # relative asset/API paths need the trailing slash
        return RedirectResponse(REPLAY_MOUNT + "/", status_code=307)

    app.mount(REPLAY_MOUNT, sub)


def _engine_name(engine: ServeEngine) -> str:
    return getattr(engine, "name", type(engine).__name__)


def _mount_spa(app: FastAPI, dist: Path) -> None:
    index = dist / "index.html"

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path == "api" or path.startswith("api/"):
            raise HTTPException(404, "not found")
        if path:
            f = (dist / path).resolve()
            if f.is_relative_to(dist) and f.is_file():
                return FileResponse(f)
        if index.is_file():
            return FileResponse(index)
        raise HTTPException(404, "not found")
