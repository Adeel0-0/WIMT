"""FastAPI application factory.

    create_app(engine=None)  ->  FastAPI

Engine selection when `engine` is None happens at startup (lifespan), from env:
  TLE_ENGINE=fake (default) | lake   and   TLE_LAKE=data/lake
`lake` imports `tle.serve.engine.LakeEngine` lazily; if that fails the app logs a warning
and falls back to `FakeEngine`, so it always boots. `/readyz` is 503 until an engine is set.
Static `web/dist` (or TLE_WEB_DIST / `static_dir`) is served at "/" with SPA fallback.
"""
from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool

from tle.api.replay import SessionManager
from tle.api.routes.v1 import router as v1_router
from tle.serve.contract import ServeEngine

log = logging.getLogger("tle.api")
ROOT = Path(__file__).resolve().parents[2]
CORS_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173"]


def load_engine(kind: str | None = None) -> ServeEngine:
    kind = (kind or os.environ.get("TLE_ENGINE") or "fake").lower()
    if kind == "lake":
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


def create_app(engine: ServeEngine | None = None, *, static_dir: Path | str | None = None,
               reports_dir: Path | str | None = None, tick_s: float = 1.0,
               heartbeat_s: float = 15.0) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if app.state.engine is None:
            app.state.engine = await run_in_threadpool(load_engine)
            log.info("engine ready: %s", _engine_name(app.state.engine))
        yield
        # Persist the write-once forecast ledger (LakeEngine only) on shutdown.
        flush = getattr(app.state.engine, "flush_ledger", None)
        if callable(flush):
            try:
                n = await run_in_threadpool(flush)
                log.info("ledger flushed: %s", n)
            except Exception:  # never block shutdown on the ledger
                log.exception("ledger flush failed")

    app = FastAPI(title="Rail ETA API", version="0.4.0", lifespan=lifespan)
    app.state.engine = engine
    app.state.sessions = SessionManager()
    app.state.reports_dir = Path(reports_dir or os.environ.get("TLE_REPORTS", ROOT / "reports"))
    app.state.tick_s, app.state.heartbeat_s = tick_s, heartbeat_s
    app.add_middleware(CORSMiddleware, allow_origins=CORS_ORIGINS, allow_credentials=False,
                       allow_methods=["*"], allow_headers=["*"])
    app.include_router(v1_router)
    # Phase 5 rider routers (one module per card). Missing modules are skipped so the app
    # always boots while cards are in progress.
    import importlib  # noqa: PLC0415

    for mod in ("connections", "alerts", "chat", "crowd", "geo"):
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
                "sessions": len(app.state.sessions)}

    # Prometheus /metrics (C26). Registered before the SPA catch-all so it is not shadowed.
    from tle.api.metrics import install_metrics  # noqa: PLC0415

    install_metrics(app)

    dist = Path(static_dir or os.environ.get("TLE_WEB_DIST", ROOT / "web" / "dist"))
    if dist.is_dir():
        _mount_spa(app, dist.resolve())
    return app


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
