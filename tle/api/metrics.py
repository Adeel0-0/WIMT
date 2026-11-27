"""Prometheus `/metrics` endpoint (card C26). Hand-written text exposition format 0.0.4, no deps.

    install_metrics(app) -> Metrics      # call in create_app() before the SPA catch-all

Exposed series (all prefixed `tle_`):
  http_requests_total{method,route,status}           counter, one per matched route template
  http_request_duration_seconds{method,route}        histogram (time until the response body ends;
                                                     SSE streams therefore land in the top buckets)
  sse_active_streams                                 gauge, open text/event-stream responses
  replay_sessions                                    gauge, live replay sessions
  engine_loaded{engine}                              gauge 1/0
  engine_warmup_seconds                              gauge, time the lifespan startup took (engine load)
  ledger_rows_pending                                gauge, forecast-ledger rows not yet flushed (LakeEngine)
  alert_subscriptions{state}                         gauge, rider alert subscriptions by state
  process_resident_memory_bytes                      gauge, Linux only (/proc/self/status); omitted elsewhere
  process_uptime_seconds                             gauge
  build_info{version}                                gauge 1

The route label is the route *template* (`/api/v1/runs/{run_id}`), never the raw path, so label
cardinality stays bounded; unmatched requests are labelled `unmatched`.
"""
from __future__ import annotations

import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse

BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"


def _esc(v: object) -> str:
    return str(v).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _labels(**kv: object) -> str:
    if not kv:
        return ""
    return "{" + ",".join(f'{k}="{_esc(v)}"' for k, v in kv.items()) + "}"


def _num(x: float) -> str:
    if x == float("inf"):
        return "+Inf"
    return repr(float(x)) if isinstance(x, float) else str(x)


def rss_bytes() -> int | None:
    """Resident set size from /proc (Linux containers/VMs); None when unavailable."""
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


class Metrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.requests: dict[tuple[str, str, str], int] = {}
        # (method, route) -> [bucket counts..., +Inf count], sum
        self.hist: dict[tuple[str, str], list] = {}
        self.sse_active = 0
        self.warmup_s: float | None = None
        self.started = time.monotonic()

    def observe(self, method: str, route: str, status: int, seconds: float) -> None:
        with self._lock:
            k = (method, route, str(status))
            self.requests[k] = self.requests.get(k, 0) + 1
            h = self.hist.get((method, route))
            if h is None:
                h = self.hist[(method, route)] = [[0] * (len(BUCKETS) + 1), 0.0]
            counts = h[0]
            for i, b in enumerate(BUCKETS):
                if seconds <= b:
                    counts[i] += 1
            counts[-1] += 1
            h[1] += seconds

    def sse(self, delta: int) -> None:
        with self._lock:
            self.sse_active += delta

    # -- exposition -----------------------------------------------------------------------
    def render(self, app: FastAPI) -> str:
        out: list[str] = []

        def head(name: str, kind: str, help_: str) -> None:
            out.append(f"# HELP tle_{name} {help_}")
            out.append(f"# TYPE tle_{name} {kind}")

        def line(name: str, value: float, **labels: object) -> None:
            out.append(f"tle_{name}{_labels(**labels)} {_num(value)}")

        with self._lock:
            requests = dict(self.requests)
            hist = {k: ([*v[0]], v[1]) for k, v in self.hist.items()}
            sse_active = self.sse_active

        head("http_requests_total", "counter", "HTTP requests by method, route template and status.")
        for (m, r, s), n in sorted(requests.items()):
            line("http_requests_total", n, method=m, route=r, status=s)

        head("http_request_duration_seconds", "histogram", "HTTP request duration (until body end).")
        for (m, r), (counts, total) in sorted(hist.items()):
            for b, c in zip(BUCKETS, counts):
                line("http_request_duration_seconds_bucket", c, method=m, route=r, le=_num(b))
            line("http_request_duration_seconds_bucket", counts[-1], method=m, route=r, le="+Inf")
            line("http_request_duration_seconds_sum", round(total, 6), method=m, route=r)
            line("http_request_duration_seconds_count", counts[-1], method=m, route=r)

        head("sse_active_streams", "gauge", "Open server-sent-event streams.")
        line("sse_active_streams", sse_active)

        st = app.state
        sessions = getattr(st, "sessions", None)
        head("replay_sessions", "gauge", "Live replay sessions.")
        line("replay_sessions", len(sessions) if sessions is not None else 0)

        engine = getattr(st, "engine", None)
        head("engine_loaded", "gauge", "1 when a serving engine is loaded.")
        name = getattr(engine, "name", type(engine).__name__) if engine is not None else "none"
        line("engine_loaded", 1 if engine is not None else 0, engine=name)
        if self.warmup_s is not None:
            head("engine_warmup_seconds", "gauge", "Seconds the startup (engine load) took.")
            line("engine_warmup_seconds", round(self.warmup_s, 6))

        ledger = getattr(engine, "ledger", None)
        head("ledger_rows_pending", "gauge", "Forecast-ledger rows not yet flushed to the lake.")
        pending = 0
        if ledger is not None:
            try:
                pending = max(0, len(ledger) - int(getattr(ledger, "_flushed", 0)))
            except Exception:  # noqa: BLE001 — metrics must never fail the scrape
                pending = 0
        line("ledger_rows_pending", pending)

        head("alert_subscriptions", "gauge", "Rider alert subscriptions by state.")
        alerts = getattr(st, "alerts", None)
        by_state: dict[str, int] = {}
        if alerts is not None:
            try:
                for sub in alerts.list():
                    s = getattr(sub, "state", "unknown")
                    by_state[s] = by_state.get(s, 0) + 1
            except Exception:  # noqa: BLE001
                by_state = {}
        for s in ("idle", "pending", "cooldown", "expired"):
            by_state.setdefault(s, 0)
        for s, n in sorted(by_state.items()):
            line("alert_subscriptions", n, state=s)

        rss = rss_bytes()
        if rss is not None:
            head("process_resident_memory_bytes", "gauge", "Resident memory of the API process.")
            line("process_resident_memory_bytes", rss)
        head("process_uptime_seconds", "gauge", "Seconds since the metrics registry was created.")
        line("process_uptime_seconds", round(time.monotonic() - self.started, 3))
        head("build_info", "gauge", "API build information.")
        line("build_info", 1, version=app.version)
        return "\n".join(out) + "\n"


class MetricsMiddleware:
    """Pure ASGI middleware (does not buffer streaming/SSE bodies)."""

    def __init__(self, app, metrics: Metrics):
        self.app, self.metrics = app, metrics

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        t0 = time.perf_counter()
        status = {"code": 500, "sse": False}

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
                for k, v in message.get("headers", []):
                    if k.lower() == b"content-type" and v.startswith(b"text/event-stream"):
                        status["sse"] = True
                        self.metrics.sse(+1)
                        break
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            if status["sse"]:
                self.metrics.sse(-1)
            route = scope.get("route")
            tmpl = getattr(route, "path", None) or "unmatched"
            self.metrics.observe(scope.get("method", "GET"), tmpl, status["code"],
                                 time.perf_counter() - t0)


def install_metrics(app: FastAPI) -> Metrics:
    """Add the middleware, time the lifespan startup, and register GET /metrics."""
    metrics = Metrics()
    app.state.metrics = metrics
    app.add_middleware(MetricsMiddleware, metrics=metrics)

    original = app.router.lifespan_context

    @asynccontextmanager
    async def timed_lifespan(a):
        t0 = time.perf_counter()
        async with original(a) as state:
            metrics.warmup_s = time.perf_counter() - t0
            yield state

    app.router.lifespan_context = timed_lifespan

    @app.get("/metrics", include_in_schema=False)
    def metrics_endpoint(request: Request):
        return PlainTextResponse(metrics.render(request.app), media_type=CONTENT_TYPE)

    return metrics
