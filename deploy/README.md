# Deploying Rail ETA

Three paths. All use the same image (`Dockerfile`) or the same entry points
(`python -m tle.api`, `jobs/daily.py`, `jobs/retrain.py`). Every env var is listed in
[`env.example`](env.example). Nothing here has been activated: you create the accounts, repos and
secrets yourself.

| Path | Cost | Card needed | Good for |
|---|---|---|---|
| (a) GitHub Actions + private HF dataset + HF Space | ₹0 | No | v0: replay demo, daily batch |
| (b) VM + systemd (Azure for Students / Oracle Free) | ₹0 | Azure Students: no. Oracle: yes | v1: live collector, always-on API |
| (c) Local Docker | ₹0 | No | demo laptop, testing |

Endpoints for any path: `/healthz` (liveness), `/readyz` (engine loaded), `/metrics`
(Prometheus text), `/api/v1/...`, and the web UI at `/`.

---

## (a) Free, no card: GitHub Actions + private HF dataset + HF Space

1. **HF dataset for the lake** (huggingface.co -> New -> Dataset): name `rail-eta-lake`,
   visibility **Private**. Upload the current lake once from your machine:
   ```bash
   uv run hf auth login                      # paste a WRITE token (huggingface.co/settings/tokens)
   uv run hf upload-large-folder <hf-user>/rail-eta-lake data/lake --repo-type dataset
   ```
   The lake is ~1.1 GB today. Later runs push only changed partitions
   (`deploy/hf_sync.py push`). Model/report outputs go under `_artifacts/` in the same repo.
2. **HF tokens**: create a fine-grained token with *write* on that dataset (for Actions) and,
   optionally, a *read* token for the Space.
3. **GitHub repo** (private is fine). Settings -> Secrets and variables -> Actions:
   - Variables: `HF_LAKE_REPO` = `<hf-user>/rail-eta-lake`
   - Secrets: `HF_TOKEN` = the write token
4. **Workflows** (`.github/workflows/`):
   - `ci.yml` — every push/PR: `uv sync --frozen` + `pytest`, web `npm ci/test/build`, Docker build + smoke.
   - `daily.yml` — 00:30 UTC (06:00 IST) + manual: pull lake -> `jobs/daily.py` -> push changed
     partitions + reports. Exit code 2 fails the run and pushes nothing. Without `HF_LAKE_REPO` it
     succeeds with a "skipped" notice.
   - `retrain.yml` — Sundays 08:00 IST + manual; **dry run by default**. To promote a champion, run
     it manually with `dry_run` unchecked. Uploads `models/` and `reports/` to `_artifacts/`.
   Both writers share the `lake-writer` concurrency group so they never overlap.
   Runner note: the lock pins PyPI torch (CUDA wheels, ~3 GB) so the first install is slow; the
   uv cache makes later runs faster.
5. **HF Space** (New -> Space -> SDK **Docker**, hardware CPU basic, free). Push the files listed
   in [`hf-space/README.md`](hf-space/README.md) (that file is the Space README with the
   `sdk: docker` / `app_port: 7860` header). Set `TLE_ENGINE=fake` for a no-data demo, or
   `TLE_ENGINE=lake` + `HF_LAKE_REPO` + secret `HF_TOKEN` (read) to pull the lake at boot.
6. Check: `https://<hf-user>-<space>.hf.space/readyz` -> `{"status":"ready","engine":...}`.

## (b) VM with systemd (v1)

Oracle Cloud Free Tier requires a credit card for sign-up; **Azure for Students** does not
(student email verification, $100 credit). Any Ubuntu 22.04+/Debian 12 VM with 2 vCPU / 8 GB works.

```bash
sudo apt-get update && sudo apt-get install -y git libgomp1 python3.12 python3.12-venv
curl -LsSf https://astral.sh/uv/install.sh | sh            # or: pipx install uv
sudo useradd --system --create-home --home-dir /opt/rail-eta raileta
sudo -u raileta git clone <your-repo-url> /opt/rail-eta
cd /opt/rail-eta && sudo -u raileta env UV_PROJECT_ENVIRONMENT=/opt/rail-eta/.venv uv sync --frozen --no-default-groups
(cd web && npm ci && npm run build)                         # or copy a built web/dist
sudo mkdir -p /etc/rail-eta && sudo cp deploy/env.example /etc/rail-eta/env
sudo chmod 600 /etc/rail-eta/env && sudo chown root:root /etc/rail-eta/env
sudoedit /etc/rail-eta/env      # TLE_ENGINE=lake (or live+lake), TLE_LAKE=/opt/rail-eta/data/lake, secrets
# lake: restore from HF (needs HF_LAKE_REPO/HF_TOKEN in the env file) or rsync it over
sudo -u raileta sh -c 'set -a; . /etc/rail-eta/env; .venv/bin/python deploy/hf_sync.py pull'
sudo cp deploy/systemd/tle-*.service deploy/systemd/tle-*.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now tle-api.service tle-daily.timer tle-retrain.timer
systemctl list-timers 'tle-*'; curl -s localhost:8000/readyz
```

Units (`deploy/systemd/`):
- `tle-api.service` — API on 127.0.0.1:8000 (put Caddy/nginx in front for TLS), restarts on failure,
  graceful stop flushes the forecast ledger.
- `tle-daily.service` + `.timer` — 06:00 IST daily (`OnCalendar=... Asia/Kolkata`, `Persistent=true`),
  optional HF backup push, then `try-restart tle-api` so the API serves the refreshed lake.
- `tle-retrain.service` + `.timer` — Sundays 08:00 IST, `--dry-run` unless `TLE_RETRAIN_ARGS=` is set
  empty in the env file.
Live and replay on one server: `TLE_ENGINE=live+lake` serves the live app at `/` and the dataset
replay (past days, seek / pause / speed) at `/replay/` from the same process and port; the live
strip's "Past days" link points there (override with `TLE_REPLAY_URL`). The web build uses relative
asset paths (`base: "./"`), so the same `web/dist` serves both. Budget ~2.5 GB RSS for the replay
day state on the full pjay test split.
Logs: `journalctl -u tle-daily -n 200`. Scrape `/metrics` with Prometheus/Grafana Agent if wanted.

## (c) Local Docker (no compose)

```bash
docker build -t tle-eta:local .
# demo day, no data needed
docker run -d --name eta -p 8010:7860 -e TLE_ENGINE=fake tle-eta:local
# real lake, mounted read-only (ledger flush on stop is skipped with a log line if the mount is ro)
docker run -d --name eta-lake -p 8011:7860 -e TLE_ENGINE=lake \
  -v "$(pwd)/data/lake:/data/lake:ro" tle-eta:local
curl -s localhost:8010/readyz; curl -s localhost:8010/metrics | head
docker rm -f eta eta-lake
```

The image excludes torch and CUDA (only the offline seqnet jobs use them), runs as uid 1000, and
has a `HEALTHCHECK` on `/healthz`. The lake is never baked in: mount it or let `deploy/start.sh`
pull it from HF (`TLE_ENGINE=lake` + `HF_LAKE_REPO` + `HF_TOKEN`).

## Secrets checklist

`HF_TOKEN`, `TELEGRAM_BOT_TOKEN`, `ANTHROPIC_API_KEY`, `TLE_SALT`, `TLE_HANDOFF_SECRET` go only in
GitHub Secrets, HF Space secrets, or `/etc/rail-eta/env` (mode 600), never in git. Telegram also
needs `TLE_TELEGRAM_SEND=1` before anything is sent; chat answers 503 until a key is set.
