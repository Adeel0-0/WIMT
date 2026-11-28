# Rail ETA — API + web image (card C26).
#   docker build -t tle-eta:local .
#   docker run -p 8010:7860 -e TLE_ENGINE=fake tle-eta:local
#   docker run -p 8010:7860 -v "$PWD/data/lake:/data/lake:ro" -e TLE_ENGINE=lake tle-eta:local
# Port 7860 is the Hugging Face Spaces default (app_port in deploy/hf-space/README.md).
# The lake is NOT baked in: mount it at /data/lake (or restore it from the HF dataset first).

# ---- 1. web: build web/dist ---------------------------------------------------------------
FROM node:24-bookworm-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

# ---- 2. python deps from uv.lock (frozen) -------------------------------------------------
FROM python:3.12-slim-bookworm AS deps
COPY --from=ghcr.io/astral-sh/uv:0.13.6 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /app
COPY pyproject.toml uv.lock ./
# torch lives in the `seq` dependency group (offline seqnet jobs only; the API never imports
# it). --no-default-groups drops both `dev` and `seq` from the serving image.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-default-groups --no-install-project

# ---- 3. runtime ---------------------------------------------------------------------------
FROM python:3.12-slim-bookworm AS runtime
# libgomp1: OpenMP runtime required by LightGBM.
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*
# uid 1000 is what Hugging Face Spaces runs Docker apps as.
RUN useradd --create-home --uid 1000 app && mkdir -p /data/lake && chown -R app:app /data
COPY --from=deps /opt/venv /opt/venv
WORKDIR /app
COPY --chown=app:app tle/ tle/
COPY --chown=app:app jobs/ jobs/
COPY --chown=app:app models/ models/
COPY --chown=app:app reports/ reports/
COPY --chown=app:app deploy/hf_sync.py deploy/start.sh deploy/
# strip CRLF in case the checkout happened on Windows
RUN sed -i "s/[[:cntrl:]]$//" deploy/start.sh && chmod +x deploy/start.sh
COPY --from=web --chown=app:app /web/dist web/dist
ENV PATH="/opt/venv/bin:$PATH" PYTHONPATH=/app PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8 \
    TLE_ENGINE=fake TLE_LAKE=/data/lake TLE_WEB_DIST=/app/web/dist TLE_REPORTS=/app/reports \
    TLE_ALERTS_DB=/data/alerts.db
USER app
VOLUME ["/data"]
EXPOSE 7860
# Lake engine warm-up can take minutes on a full lake: generous start period.
HEALTHCHECK --interval=30s --timeout=5s --start-period=300s --retries=3 \
    CMD python -c "import os,sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('PORT', '7860'), timeout=4).status == 200 else 1)"
# deploy/start.sh optionally restores the lake from HF (TLE_ENGINE=lake + HF_LAKE_REPO), then runs
#   exec python -m tle.api --host 0.0.0.0 --port ${PORT:-7860} --engine ${TLE_ENGINE:-fake}
CMD ["sh", "deploy/start.sh"]
