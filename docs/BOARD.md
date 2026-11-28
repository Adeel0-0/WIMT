# Agent board — Phase 8 (live mode: today's ETAs, user-approved 2026-11-28)

Plan: `docs/live-mode-plan.md`. Contract: `tle/live/contract.py` (integrator-owned — import, never edit).
Source: RailRadar API. **No key yet** (user is getting one): build and test against recorded
fixtures only; no real RailRadar calls, no git, no pushes. The user's dev API may be on :8000 —
leave it; use ports 8010+ and stop your servers. Always `uv run --no-sync`.
Gate for every card: its own tests pass, the full suite still passes for touched modules,
no edits outside scope, handoff in `docs/handoffs/<card>.md`.

| Card | Title | Owner | State | Scope |
|---|---|---|---|---|
| C34 | RailRadar HTTP client + pure adapter | agent-rr | **Review** (39 tests; integrator set board-time quality 0.8; real-API field checks listed in handoff) | `tle/live/client.py`, `tle/ingest/railradar.py`, `tests/test_railradar.py`, `tests/fixtures/railradar/*` |
| C35 | Quota budget + collector job | agent-collector | **Review** (22 tests; open Qs in handoff: client ctor, parse_exceptions, shared state file, sandbox config) | `tle/live/budget.py`, `tle/live/collector.py`, `jobs/collector.py`, `deploy/systemd/tle-collector.service`, `tests/test_collector.py` |
| C36 | LiveEngine + live API mode | agent-liveserve | **Review** (15 new tests, full suite 343; hooks for integrator: engine state_factory, hold PIT, `--engine live`, 2-day window) | `tle/serve/live.py`, `tle/serve/state.py` (availability option only), `tle/api/app.py`, `tle/api/replay.py`, `tle/api/routes/live.py`, `.claude/launch.json`, `tests/test_live_engine.py` |
| C37 | Web LIVE mode | agent-liveweb | **Merged** (101 web tests; build OK; scoreboard uses meta.champion + live card) | `web/**` |
| C38 | Live scoring + current-champion scoreboard | agent-livescore | **Review** (39 tests; scoreboard_current = lgbm_q_r20261127 MAE 8.86 vs CF 14.14; ledger needs a `mode` column; lag_stress still v2) | `tle/ops/live_score.py`, `jobs/daily.py`, `tle/api/routes/v1.py` (scoreboard route only), `reports/scoreboard_current.*`, `tests/test_live_score.py` |
| C39 | Integrate, browser check, commit | integrator | **Merged** (real-key smoke test still waits for the user's key) | — |

**C39 integration (2026-11-28):** C34–C38 merged (C34/C35/C36/C38 rows above were reviewed and merged too).
Integrator changes: board-time quality 0.8 (RailRadar `departedAt` may be sched+delay),
`python -m tle.api --engine live`, launch config `tle-api-live`, live pages re-query the corridor
every 15 s instead of every second. Suite: **382 py + 101 web passed**, web build OK.
Browser (live engine on the real lake, no key): LIVE badge + real IST clock, no replay controls,
"not connected" notice, search 12712 → "Could not get live data … add a RailRadar API key", no errors.
Open: ledger `mode` column; hold scenario still uses occurred_at+LAG in live mode; engine
state_factory hook; 2-day window misses 36 h+ runs; lag-stress card still from v2; check the real
API fields listed in docs/handoffs/C34.md once a key exists.

---

# Agent board — Phase 7 (remaining plans, user-approved 2026-11-27)

User choices: product gaps, real map, data fixes + 2025 archive; integrator implemented default
policies (labels, overdue HOLD+WIDEN, connection with paired history, alert floor); approved
downloads: datameet stations.json, airport METAR (not used: weather not selected), CUDA PyTorch;
promote a retrained champion at the end. Still no outward actions (no push/repo/deploy/sends).
Geo contract: `GeoStation`, `GeoRun` in tle/serve/contract.py; routes
`GET /api/v1/geo/stations?stations=` → GeoStation[], `GET /api/v1/geo/runs?stations=&at=|session=`
→ GeoRun[], `GET /api/v1/geo/track?stations=` → `{"type":"LineString","coordinates":[[lon,lat],…]}`.

| Card | Title | Owner | State | Scope |
|---|---|---|---|---|
| C29 | Data fixes, relabel, disrupted runs, 2025 archive ablation | agent-data | Running | `tle/ingest/validate.py`, `tle/features/build.py`, `jobs/relabel.py`, `jobs/archive_ablation.py`, `tests/test_data_fixes.py` |
| C30 | Product gaps + web map view | agent-product | Running | `web/**`, `tle/api/sse.py`, `tle/api/routes/{chat,crowd,alerts}.py`, `tle/rider/{crowd,alerts}.py`, `tle/serve/engine.py` (hold cache only), `tests/test_product_gaps.py` |
| C31 | Geo backend: datameet stations → geo routes | agent-geo | Running | `tle/geo/*`, `tle/api/routes/geo.py`, `tests/test_geo.py` |
| C32 | CUDA PyTorch + seqnet v2 on GPU | agent-gpu | Running | `pyproject.toml` ([tool.uv] index/sources only), `uv.lock`, `tle/models/seqnet/*`, `jobs/train_seqnet.py`, `tests/test_seqnet.py` |
| C33 | Promote champion, demo update, commit | integrator | Backlog | — |

---

# Agent board — Phase 6 (automation + demo)

No outward actions: no git init/commit/push, no GitHub/HF repo creation, no real Telegram/Claude
calls, no deploys. Build the artifacts and verify them locally; the user activates them later.
Champion: `models/lgbm_q_v2`; challenger: `models/seqnet_v1`. A dev API may be running on :8000
(leave it); use ports 8010+ for your own servers and stop them when done.

| Card | Title | Owner | State | Scope |
|---|---|---|---|---|
| C25 | Daily pipeline + prospective eval + retrain gate + champion pointer | agent-ops | **Merged** | 13 tests; first prospective day 2026-11-24: champion 8.81 vs CF 13.92 (−36.7%), coverage 79.2%, drift OK; retrain dry-run WOULD PROMOTE (−1.4%) — not promoted |
| C26 | CI, Dockerfile, deploy kit, /metrics | agent-deploy | **Merged (Docker unverified)** | 8 tests; Docker Desktop engine won't start (WSL) — image not built; install path verified in a scratch venv (~0.7 GB est.) |
| C27 | README, demo cue sheet, rehearsal checker | agent-demo | **Merged** | `jobs/demo_check.py` 56/56 PASS on the lake API |
| C28 | Integrate | integrator | **Merged** | torch → `seq` dependency group (default locally; Docker `--no-default-groups`, CI `--no-group seq`), test_seqnet importorskip, `.gitattributes`. Suite 254 passed; demo_check 56/56 |

---

# Agent board — Phase 5 (rider services)

Contract: `tle/rider/contract.py` (+ schemas appended to `docs/api-schemas.json`); user-owned
`tle/rider/policy.py` (`classify_connection`, `alert_should_fire`) — call, never edit.
Each backend card owns ONE router module `tle/api/routes/<name>.py` exposing `router`
(prefix `/api/v1`); `tle/api/app.py` auto-includes connections/alerts/chat/crowd.
Any route taking a time accepts `session=ID` (replay clock) or `at=ISO`, like Phase 4.
No real outbound messages or paid API calls during development: Telegram and Claude are
used only through fakes in tests; real use needs env `TELEGRAM_BOT_TOKEN` / `ANTHROPIC_API_KEY`
supplied by the user later.

| Method | Path | Body / query | Returns | Card |
|---|---|---|---|---|
| POST | `/connections/assess` | ConnectionRequest (+`session`) | ConnectionView | C19 |
| GET | `/connections/candidates?run_id=&station=&session=` | — | Backup[] (outbound trains leaving `station` in the next 3 h) | C19 |
| POST | `/alerts/subscriptions` | SubscriptionRequest | Subscription | C20 |
| GET | `/alerts/subscriptions?session=` | — | Subscription[] | C20 |
| DELETE | `/alerts/subscriptions/{sub_id}` | — | 204 | C20 |
| GET | `/alerts/unsubscribe/{token}` | — | plain confirmation page | C20 |
| GET | `/alerts?session=` | — | AlertEvent[] (newest first) | C20 |
| SSE | `/stream` | existing | adds `alert` events for the session's subscriptions | C20 |
| POST | `/chat` | ChatRequest | ChatResponse (503 + `detail` when no API key) | C21 |
| POST | `/crowd/reports` | CrowdReportRequest (+`session`) | CrowdReport | C22 |
| GET | `/crowd/reports?session=&stations=` | — | CrowdReport[] (recent, by status) | C22 |
| POST | `/handoff` | HandoffRequest (+`session`) | HandoffView | C22 |
| POST | `/handoff/mock-partner` | signed JSON | `{received, verified}` (simulated partner) | C22 |

| Card | Title | Owner | State | Scope |
|---|---|---|---|---|
| C19 | Connection engine + paired history | agent-connect | **Merged** | 11 tests |
| C20 | Alerts: rules, hysteresis, in-app + Telegram adapter | agent-alerts | **Merged** | 17 tests |
| C21 | Claude chat assistant with tools | agent-chat | **Merged** | 9 tests; no real calls (503 without key) |
| C22 | Crowd reports + cab/food handoff | agent-crowd | **Merged** | 25 tests |
| C23 | Web UI for rider services | agent-web2 | **Merged** | 45 web tests; interrupted by usage limit, resumed |
| C24 | Integrate + browser verification | integrator | **Merged** | Real lake: 17215→12704 @BZA at_risk on margins, paired 23/25; actual 17215 arr 21:26 (in window), 12704 dep 21:51 (3 min past window hi) → made with 15 min spare. Chat 503 OK. |

**Suite:** 233 Python + 45 web tests. Weather fusion deferred (needs external data approval).

---

# Agent board — Phase 4 (product)

Contract: `tle/serve/contract.py` (pydantic shapes, `ServeEngine` protocol, freshness ladder),
JSON Schemas in `docs/api-schemas.json`, user policy stub `tle/serve/policy.py::overdue_policy`.

API routes (all JSON, ISO-8601 UTC; prefix `/api/v1`):
| Method | Path | Returns |
|---|---|---|
| GET | `/replay/info` | ReplayInfo |
| GET | `/corridor?stations=A,B,…` | CorridorStation[] |
| GET | `/corridor/runs?stations=…&at=ISO` | RunSummary[] |
| GET | `/runs/find?train_no=12704&date=2026-11-20` | `{run_id}` (404 if none) |
| GET | `/runs/{run_id}?at=ISO` | RunView |
| GET | `/runs/{run_id}/stops/{seq}/history?at=ISO` | StopForecast[] |
| GET | `/stations/{code}/board?at=ISO&window=120` | BoardRow[] |
| GET | `/forecasts/{fc_id}/explain` | ExplainView |
| POST | `/scenarios/hold` `{stations, at, run_id, station, minutes}` | HoldRow[] |
| GET | `/scoreboard` | scoreboard JSON (reports/scoreboard_v2.json + lag_stress_v2.csv rows) |
| POST | `/replay/sessions` `{start, speed}` | `{session_id, at, speed, paused}` |
| PATCH | `/replay/sessions/{id}` `{at?, speed?, paused?}` | same |
| GET | `/stream?session=ID&stations=…` | SSE of StreamEvent (`clock` each tick; `run.status`/`forecast.revised`/`freshness.changed` on change) |
| GET | `/healthz`, `/readyz` | status |
`run_id` contains `:` → URL-encode it. Static `web/dist` served at `/` when present.

| Card | Title | Owner | State | Scope |
|---|---|---|---|---|
| C15 | Serving engine on the lake | agent-engine | **Merged** | 13 tests; run_view 11 ms, corridor 42 ms cold, warm-up 3 s, 2.7 GB; v2 day rebuild identical (254,483 rows) |
| C16 | FastAPI app, replay sessions, SSE, FakeEngine | agent-api | **Merged** | 15 tests |
| C17 | Web app | agent-web | **Merged** | `npm run build` OK, 27 vitest tests |
| C18 | Wire LakeEngine into API, browser verification | integrator | **Merged** | `/api/v1/healthz` alias (web probe), ledger flush on shutdown; browser-verified on real lake (12712 → BZA: model 21:39 [21:30–21:51], actual 21:33, carry-forward 22:10) |

**Suite:** 171 Python + 27 web tests pass. Run: `uv run python -m tle.api --engine lake` → http://127.0.0.1:8000

---

# Agent board — Phase 3 (network modelling)

Contract additions: `contract.CONTEXT_FEATURES` (ctx_*), `OWN_FEATURES_V2` / `FEATURES_V2` for the ablation.
Champion to beat: `models/lgbm_q_v2` (test MAE 8.8, coverage 79–80% at all freshness tiers).
torch 2.15 **CPU** build installed (an RTX 3060 exists; CUDA build not installed).

| Card | Title | Owner | State | Scope | Acceptance |
|---|---|---|---|---|---|
| C11 | Segment graph + event-graph delay propagation + hold scenario | agent-network | **Merged** | 9 tests; 8,612 nodes / 32,173 edges; `jobs/hold_demo.py` |
| C12 | Point-in-time corridor context features | agent-context | **Merged** | 7 tests; exact, 0/300 brute-force mismatches; ~2 min for full build |
| C13 | Neural multi-stop quantile model (shadow) | agent-neural | **Merged** | 9 tests; test MAE 8.76 vs lgbm_q_v2 8.83 (−0.8%, CI < 0), cov 79.5%; `reports/seqnet_v1.md` |
| C14 | Wire context → features v3, ablation, shadow comparison | integrator | **Merged** | ctx_* −0.13% only → not adopted (`reports/ablation_v3.md`) |

**Suite:** 143 passed. **Decision:** champion stays `lgbm_q_v2` (CPU-cheap, SHAP-explainable); `seqnet_v1` runs as shadow/challenger.

---

# Agent board — Phase 2 (forecast core)

Contract: `tle/features/contract.py` (example table, features, labels, split, horizon buckets).
While the pjay_2025 ingest runs, `tle.exe` is locked: **always `uv run --no-sync`**.

| Card | Title | Owner | State | Scope | Acceptance |
|---|---|---|---|---|---|
| C6 | Point-in-time training-set builder | agent-features | **Merged** | 9 tests; real build 11.56M rows (20% of runs) in 16 s, 2.8 GB peak |
| C7 | Baselines + LightGBM quantiles + conformal + ordering | agent-models | **Merged** | 15 tests; 2M rows × 200 rounds fit in 47 s |
| C8 | Evaluation metrics + report | agent-eval | **Merged** | 10 tests |
| C9 | Train job + real-data run | integrator | **Merged** | Test MAE 8.8 vs carry-forward 14.0 (−37%); coverage 79–80% per horizon; `reports/scoreboard.md` |
| C10 | v2: evidence age + freshness calibration | integrator | **Merged** | Coverage 79–80% at every evidence age 0–30 min (v1 fell to 68%); `reports/scoreboard_v2.md`, `reports/lag_stress_v2.md`. Champion = lgbm_q_v2 |

Suite: 114 passed. Known: horizon_min ≈ sched_gap_min − 2 on this data (redundant); 10-25..10-27 thin outage days stay in train; exception runs (incl. "incomplete", ~5.6%) excluded in v1.

---

# Agent board — Phase 1 (data foundation)

Integrator: main Claude session. Not a git repo, so isolation = **disjoint file scopes**.
Shared contracts: `tle/core/*`, `tle/ingest/base.py`, `tle/ingest/labels.py`, `pyproject.toml`.
Gate for every card: its tests pass, no edits outside scope, handoff in `docs/handoffs/<card>.md`.

| Card | Title | Owner | State | Evidence |
|---|---|---|---|---|
| C1 | Lake writer / reader / quarantine / manifest | agent-lake | **Merged** | 19 tests. Integrator changed default write to **merge (upsert by key)** after C2 found split partitions. |
| C2 | pjay-in adapter (live + 2025) | agent-pjay | **Merged** | 12 tests. Integrator replaced env-var tz workaround with PyArrow UTC relabel. |
| C3 | IIT KGP + datameet adapters | agent-static | **Merged** | 16 tests. Parsing assumptions unverified on real files (see C3 handoff). |
| C4 | Validation + audit report | agent-audit | **Merged** | 21 tests. |
| C5 | CLI + integration | integrator | **Merged** | `tle ingest/audit`; 4 integration tests incl. split-file merge + idempotent rerun. |

**Suite:** `PYTHONIOENCODING=utf-8 uv run pytest -q` → 80 passed.

## Integration fixes made by integrator
1. `tzdata` added (UTC values failed to convert on Windows).
2. Polars 2.2 panics on `timestamp[tz=+05:30]` → pjay reads via PyArrow and relabels tz as UTC.
3. pjay_live groups runs by *finish* date, lake partitions by *origin* date → writer now merges.
4. Event ids no longer use Polars `hash` (unstable across versions) → `key|key|epoch_ms` string.

## Blocked / next
| Item | Owner | Next action |
|---|---|---|
| Label policy (`tle/ingest/labels.py`) | **you** | Decide which actual times count as labels; iitkgp/pjay_2025 currently yield 0 eligible rows. |
| Real-data run | you → integrator | Approve download (or point at `hf://`) to verify C3 parsing + audit real files. |
| Data infra (HF repo + GH Actions) | you | Deferred by you. |
