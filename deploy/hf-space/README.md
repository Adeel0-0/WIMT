---
title: Rail ETA
emoji: 🚆
colorFrom: indigo
colorTo: blue
sdk: docker
app_port: 7860
pinned: false
short_description: Stop-level ETA forecasts with calibrated windows (replay)
---

# Rail ETA — Hugging Face Space (Docker SDK)

This file becomes the Space repo's `README.md` (the YAML header above configures the Space).
The Space builds the project's root `Dockerfile`, which serves the API + web UI on port 7860.

Space repo layout (copy from the project, see `deploy/README.md` path (a)):

```
README.md          <- this file
Dockerfile         <- project root Dockerfile
.dockerignore
pyproject.toml  uv.lock
tle/  jobs/  models/  reports/  web/  deploy/hf_sync.py  deploy/start.sh
```

Space settings -> Variables and secrets:

| Name | Kind | Value |
|---|---|---|
| `TLE_ENGINE` | variable | `fake` (demo day, no data), `lake`, or `live+lake` (live at `/`, replay at `/replay/`) |
| `HF_LAKE_REPO` | variable | `<hf-user>/rail-eta-lake` (only for `lake` / `live+lake`) |
| `HF_TOKEN` | secret | read token for the private lake dataset (only for `lake` / `live+lake`) |
| `TLE_PUBLIC_BASE_URL` | variable | `https://<hf-user>-rail-eta.hf.space` |

With `TLE_ENGINE=lake`, `deploy/start.sh` pulls the lake into `/data/lake` at boot, then starts the
API. If the pull fails the API still boots on the fake engine (`/readyz` shows `engine`).
Free CPU Spaces sleep after inactivity and have ephemeral disk: the lake is re-pulled on wake.
