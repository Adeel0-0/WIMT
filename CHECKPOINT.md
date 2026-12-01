# CHECKPOINT — Train Delay & Dynamic ETA Predictor (India only)

**Status:** ALL PHASES (0–6) COMPLETE — session closed by user 2026-11-27. Writer released.
No processes running (dev API on :8000 stopped). Resume: read "Remaining user decisions" below.
**Owner:** Claude session (writer). Release when paused.
**Last updated:** 2026-11-26
**Git:** repo initialised 2026-11-27 on branch `main`; first commit `56de400` (267 files,
no remote). Ignored: data/, .venv, web/node_modules, web/dist, experimental models
(lgbm_q_v1, lgbm_q_v3_*), reports/prospective/scores.parquet.

## Objective
Build the full India-only system described in the research brief
(`D:\Users\Windows\Downloads\train-delay-eta-research.md`): stop-level dynamic ETA
forecaster with calibrated windows, network/graph model, live map, connection
assistant, alerts, etc. User wants **as much Indian data as possible**; preprocessing later.

## Decisions (from user)
- **India only. No Finland/Belgium data.**
- Plan first, then implement phase by phase. Phase 0 = data access.
- Python 3.12 + Polars/DuckDB/LightGBM; PyTorch+PyG later; FastAPI; React+MapLibre.
- No NTES scraping without permission.

## Phase 0 deliverables
- [x] License/provenance checks of downloadable Indian sources (see `docs/data-sources.md`)
- [x] Project scaffold + this file
- [x] `docs/data-sources.md` inventory
- [x] `outreach/*.md` email/discussion drafts (user sends them — not sent)
- [x] `scripts/download_sources.py` written — **NOT RUN** (awaiting user approval to download)
- [ ] User approves downloads → run script → record manifest + sizes
- [ ] User sends outreach messages → log replies in `outreach/LOG.md`

## Checks run
- Web/HF metadata reads only. No files downloaded. No code executed.
- Toolchain: Python 3.12.1, uv 0.13.6. `py_compile scripts/download_sources.py` OK.
- Disk D: 67 GB free.

## System design (done 2026-11-26)
- `docs/system-design.html` — full HLD + LLD, published (private) at
  https://claude.ai/artifact/RBwVNy4FDnUqqMts8dBnca
- Key decisions: append-only event lake; one Clock for live/replay; write-once forecast
  ledger; freshness ladder (FRESH/AGING/STALE/DARK + OVERDUE); LightGBM champion, GNN shadow;
  v0 deploy = GitHub Actions + private HF dataset + HF Space (no card).
- User-owned code: overdue_policy(), connection classify() thresholds, alert threshold.
- User deferred infra setup (HF repo + GH Actions) to later.

## Phase 1 (data foundation) — IN PROGRESS (started 2026-11-26)
- User asked for a swarm of agents + ECC coordination (team-agent-orchestration skill).
- Board: `docs/BOARD.md`. Isolation = disjoint file scopes (no git). Handoffs: `docs/handoffs/C*.md`.
- Done by integrator: pyproject + `uv sync` (polars 2.2.0, duckdb 2.0.1, pyarrow 26);
  `tle/core/{clock,ids,schema,timeutil}.py`, `tle/ingest/{base,labels}.py`; `tests/test_core.py` 8 passed.
- C1–C5 all MERGED (see docs/BOARD.md). Full suite: 80 passed (`PYTHONIOENCODING=utf-8 uv run pytest -q`).
- CLI: `uv run tle ingest {pjay|iitkgp|datameet} --path ... [--variant pjay_live|pjay_2025] --lake data/lake`,
  `uv run tle audit --source <src>`.
- Integrator fixes: tzdata; PyArrow UTC relabel for +05:30; lake merge/upsert default; string event ids.
- User chose **stream from HF** (no bulk raw download). Processed lake lives in `data/lake` (gitignored).
- DONE: pjay_live ingested from `hf://datasets/pjay-in/indian-railways-delays/data` (45 files,
  10 Oct–25 Nov 2026) with `--chunk-files 10` in 2m40s → 389,024 runs, 10,969 trains,
  7.39M actual rows, 9.49M observations, 21,790 exceptions, ~7.6k rows quarantined at ingest.
  64.1% arrivals station-reported → 4.74M label-eligible. Delay mismatch 0%. 2,905 runs
  actual_backwards, 662 sched_backwards. Report: `data/lake/audit/pjay_live-lake.md`.
  Note: some stations (BNXR, HMZ, ANNR, PVM, TMVL…) have 100% missing actuals — likely
  suburban/EMU services that never report. New exception kind seen: `not_started`.
- RUNNING (background): pjay_2025 ingest, `--chunk-files 30` (368 files). Restart command if lost:
  `PYTHONIOENCODING=utf-8 uv run tle ingest pjay --variant pjay_2025 --path hf://datasets/pjay-in/indian-railways-delays/2025-02-08_2026-02-07 --chunk-files 30`
  (merge writes make a rerun safe).
- NOT done: iitkgp + datameet are on GitHub, not HF → not ingested; C3 parsing unverified on real files.
- `tle/ingest/labels.py::label_eligible_expr` is a placeholder for the USER to write.

## Phase 2 (forecast core) — IN PROGRESS (started 2026-11-27)
- lightgbm 4.7.0 added (`uv add --no-sync` + `uv pip install` because the background ingest locks
  tle.exe). Until that ingest ends, use `uv run --no-sync`.
- Contract: `tle/features/contract.py` (example schema, features, residual target, split, buckets).
  Default split on pjay_live: train 10/07–11/03, calib 11/05–11/11, test 11/13–11/23.
- Evidence = REPORTED observations only; run_quality never a feature; LAG = 2 min assumed.
- Running agents: C6 builder (also builds real features at data/lake/features/v=1),
  C7 models (baselines, LGBM quantile, conformal, ordering), C8 eval metrics + report.
- C6/C7/C8 MERGED; suite 114 passed. Features v1 at data/lake/features/v=1 (11.56M rows,
  20% run sample; train 10-08..11-04, calib 11-06..11-12, test 11-14..11-23).
- pjay_2025 ingest DONE (17.5M rows, 0 quarantined, 17 min). Its full audit not yet run (RAM).
- C9 DONE: `uv run python jobs/train.py --lake data/lake --features-version 1 --out models/lgbm_q_v1`
  (423 s; 6M train rows). Test 11-14..11-23, 1.89M eligible forecasts, 15.6k runs:
  MAE lgbm_q 8.8 vs carry_forward 14.0 (−37%), hist_recovery 12.0, schedule 45.1.
  Paired by horizon: −25% (0-15) … −39% (60-90); 95% day-bootstrap CIs all < 0.
  Coverage of 80% window 79.1–80.2% in every bucket; median width 5.5→35 min. Bias −1.9 min.
  Report: reports/scoreboard.md (+ .json); model: models/lgbm_q_v1/.
- pjay_2025 audit: 1.09M runs, 4,826 trains, 2025-02-08..2026-02-07, 0 quarantined, but
  0% label-eligible (no reported flags) under the placeholder label policy → unused until the
  user writes `labels.py`.
- Lag / evidence-age stress test: `jobs/lag_stress.py` (rebuilds TEST examples with
  issue_at = occurred_at + age; scores the lag-2 model unchanged; drops targets already reached).
  DONE → reports/lag_stress.{md,csv,log}. MAE lgbm vs CF by age 0/2/5/10/20/30 min:
  8.8/8.8/8.9/9.2/10.0/10.9 vs 14.0/14.0/14.1/14.7/15.9/17.1 (≈ −37% at every age).
  Coverage of 80% window: 80.9/79.7/77.7/74.9/70.8/67.7% (0-15 min bucket at 30-min age: 58%).
  Targets already reached by issue time: 0→30% at 30 min. Bias −1.9 → −2.5.
  Conclusion: accuracy robust, calibration NOT (window doesn't widen with stale evidence).
  Proposed v2 fix: train with randomized evidence age + `evidence_age_min` feature, conformal
  strata (horizon_bucket × freshness) — calibrator already supports a "freshness" column.
- Known v1 gap: no evidence-age feature, so the model can't tell stale from fresh evidence.
- v2 (user said "Yes, build v2", 2026-11-27) IN PROGRESS:
  contract: `evidence_age_min` feature, `freshness` meta col (FRESH ≤15 < AGING ≤45 < STALE),
  AGE_MAX_MIN 60, FRESH_SHARE 0.5. Builder: `age_max_min` samples age per issue event;
  leak rule now `act_arr <= evidence time` (targets passed during a gap kept).
  load_examples fills v2 cols for v1 data. Tests: 118 passed.
  Features v2 built (data/lake/features/v=2, same 11.56M rows; FRESH/AGING/STALE ≈ 62/25/13%).
  DONE. models/lgbm_q_v2 (strata horizon_bucket × freshness), reports/scoreboard_v2.md:
  test MAE 8.8 (same as v1), coverage 79.1–80.5% in EVERY freshness × horizon cell; window
  widens with age (0-15 min: FRESH 5.8 / AGING 10.1 / STALE 13.1).
  Stress test reports/lag_stress_v2.md, coverage at age 0/2/5/10/20/30 min:
  v2 79.9/79.7/79.5/79.2/79.9/79.2% vs v1 80.9/79.7/77.7/74.9/70.8/67.7%.
  0-15 bucket at 30-min age: v2 75.8% vs v1 58.1%. MAE unchanged (±0.07).
  **Champion = lgbm_q_v2.** Residual gap: short-horizon coverage at large ages (~76%) — stress
  test excludes already-passed targets but training/calibration include them.
- NOT done in Phase 2: exception runs excluded (cancelled/incomplete/diverted), only 10 test days.

## Phase 3 (network modelling) — IN PROGRESS (started 2026-11-27)
- torch 2.15.0 CPU build installed. Machine HAS an RTX 3060 Laptop GPU (6 GB) — CUDA torch
  not installed (≈2.5 GB download); offer to user later.
- Contract: CONTEXT_FEATURES (9 ctx_*) added to NUM_FEATURES; FEATURES_V2 = own-train list
  (== models/lgbm_q_v2 meta). conform_examples null-fills absent ctx_* columns. 118 passed.
- Builder: `context=True` → calls tle.features.context.add_context (C12). train.py:
  `--feature-set own|all` for the ablation.
- Running agents: C11 network graph + propagation/hold scenario, C12 context features,
  C13 neural multi-stop model (CPU, trains on v2 features, compares to lgbm_q_v2).
- C11 MERGED (9 tests): graph 8,612 nodes / 32,173 edges / 3,952 junctions at
  data/lake/ref/network; propagation + hold scenario. `jobs/hold_demo.py` reproduces the BZA
  demo (hold 12704 15 min → 20806 +15 (headway) → 07027 +10). Use POLARS_MAX_THREADS=4.
- C12 MERGED (7 tests): context.py exact PIT, 0/300 brute-force mismatches.
- Features v3 built (context=True), same 11.56M rows. Ablation (`jobs/ablation_v3.py`,
  reports/ablation_v3.md): own 8.830 vs +ctx 8.819 MAE (−0.13%, CI < 0); best subset "train
  ahead ≤20 min" −0.77%; network-delay ≥30 subset n.s. → context does NOT earn its place.
  Champion stays lgbm_q_v2 (own-train). ctx code kept for explanations/visuals.
- C13 MERGED (9 tests): models/seqnet_v1 (GRU history + causal Transformer over targets,
  monotone median by construction), trained 400k groups / 35 min CPU (budget-capped, val loss
  still falling). Test: MAE 8.76 vs lgbm_q_v2 8.83 (−0.8%, CI −0.09..−0.04), coverage 79.5%,
  large-revision share 7.6% vs 8.3%. reports/seqnet_v1.md.
- Suite 143 passed. PHASE 3 DONE. Champion lgbm_q_v2; seqnet_v1 = shadow challenger.
- Open options: CUDA torch (RTX 3060) to train seqnet on all data; lgbm+seqnet average;
  ablate seqnet history input. Next phase per plan: Phase 4 product (FastAPI + SSE, web
  timeline + MapLibre map, replay slider, freshness badges, explanations).

## Phase 4 (product) — IN PROGRESS (started 2026-11-27, user: "Start Phase 4")
- Added deps: fastapi, uvicorn[standard], httpx. Node v24.22 / npm 11 available.
- Contract: `tle/serve/contract.py` (pydantic shapes, ServeEngine protocol, ladder FRESH≤15 /
  AGING≤45 / STALE≤60 / DARK>60 / EXCEPTION, BZA_CORRIDOR), `docs/api-schemas.json`,
  route table in docs/BOARD.md. User-owned stub: `tle/serve/policy.py::overdue_policy`.
- Running agents: C15 LakeEngine (+ shared-feature refactor of build.py), C16 FastAPI/SSE/
  replay/FakeEngine, C17 web app (Vite React TS in web/).
- C15/C16/C17 MERGED; C18 done: added /api/v1/healthz+readyz aliases (web client probes them;
  without it the web fell back to mock data), ledger flush on API shutdown, .claude/launch.json
  (tle-api-fake / tle-api-lake). Browser-verified on the real lake at 2026-11-20 20:34 IST: 31
  trains on BZA corridor; 12712 Pinakini: BZA model 21:39 [21:30–21:51] vs actual 21:33 vs
  carry-forward 22:10. Suite: 171 py + 27 web passed. PHASE 4 DONE.
- Known gaps: web scrubber covers one IST day only; no train search box; corridor_runs fetched
  2–3× per minute by the client (dedupe later); `hold` re-reads the lake per call; exceptions
  other than cancelled/diverted ignored at serve time; user-owned policy stubs still placeholders
  (labels.py, policy.py::overdue_policy). Map is a schematic (no station coordinates loaded).
- Next per plan: Phase 5 rider features (connection assistant + Claude chat with tools,
  Telegram alerts, weather fusion, crowd reports, cab/food handoff), Phase 6 automation + demo.

## Phase 5 (rider services) — IN PROGRESS (started 2026-11-27, user: "Start Phase 5")
- anthropic 2.14.0 SDK added. Contract `tle/rider/contract.py`; user-owned stubs in
  `tle/rider/policy.py` (`classify_connection`, `alert_should_fire`). app.py auto-includes
  routers connections/alerts/chat/crowd (skips missing). StreamEvent += "alert","crowd.report".
- No real Telegram sends / Claude API calls during dev (fakes only); real use needs
  TELEGRAM_BOT_TOKEN / ANTHROPIC_API_KEY from the user.
- MERGED: C19 connections (11 tests; paired history from training days, data/lake/ref/paired;
  real BZA example 17215→12704 at_risk on margins, paired 23/25), C20 alerts (17 tests; Telegram
  only with TELEGRAM_BOT_TOKEN + TLE_TELEGRAM_SEND=1), C21 chat (9 tests; no real calls; model
  claude-sonnet-5-5), C22 crowd + handoff (25 tests). Integrator: chat calls assess(engine, req, at).
  Full suite 233 passed.
- C23 web UI MERGED after resume (45 web tests, build OK). C24 integration verified on the real
  lake in the browser (Connections tab, margins-only path for a DARK outbound) and via API
  (17215→12704 at BZA: at_risk / paired 23/25; actually made with 15 min spare; 12704's actual
  dep 21:51 was 3 min past its window). Chat returns 503 without ANTHROPIC_API_KEY as designed.
  Suite 233 py + 45 web. PHASE 5 DONE except weather fusion (deferred: needs external data).
- Known gaps: no crowd.report SSE events (overlay polls); crowd/alerts storage in memory unless
  TLE_ALERTS_DB; connection card doesn't auto-refresh; /chat not rate-limited.
- Open decision for user: with paired history the label still comes from margins (can show
  "at_risk" next to 92% history) — their call in classify_connection.
- Weather fusion NOT started: needs external weather downloads (METAR/Open-Meteo) and station
  coordinates (datameet, GitHub) → needs user approval; Oct–Nov data has little fog anyway.
- Integrator next (C24): run full suite, restart API (lake), rebuild web, verify in browser.

## Phase 6 (automation + demo) — IN PROGRESS (started 2026-11-27, user: "Start Phase 6")
- Tooling: Docker 25, git 2.55 (folder NOT a git repo — don't init/commit without the user).
- HF now has data/2026/11/2026-11-26.parquet → service date 2026-11-24 is a genuinely
  prospective day (never used by the frozen champion).
- Running agents: C25 daily pipeline + prospective eval + retrain/promotion gate + CHAMPION
  pointer; C26 CI workflows + Dockerfile + deploy kit + /metrics; C27 README + docs/DEMO.md +
  jobs/demo_check.py. Rule: no outward actions (no git, repo creation, pushes, deploys, sends).
- ALL MERGED (see BOARD Phase 6). Suite 254 passed; `jobs/demo_check.py` 56/56 PASS.
  Prospective 2026-11-24 (never-seen day): champion 8.81 vs CF 13.92 (−36.7%), cov 79.2%;
  seqnet 8.74. Daily job idempotent (2nd run no-op). Lake now includes the 2026-11-26 file.
  Retrain dry-run (reports/retrain_20261127T133219.md): candidate −1.4% MAE, would promote —
  NOT promoted (user decision; promotion changes demo numbers → re-run demo_check / update DEMO.md).
  Dry-run features at data/lake/features/v=2r20261127 (153 MB, deletable).
- torch moved to dependency group `seq` (tool.uv default-groups = dev, seq).
- Corrections recorded: single-train windows do NOT visibly widen with age (≈1–3 min; horizon
  shrinks as age grows); README/DEMO say "holds width, then ETA withdrawn at DARK". Possible
  label problem: 67256 at BZA has an actual ~14 h after its window (relevant to labels.py).
- PHASE 6 DONE. Remaining user decisions/actions: git init + first commit; create GitHub repo
  + private HF dataset (HF_LAKE_REPO, HF_TOKEN) to activate workflows; upgrade Docker Desktop
  (engine fails under WSL) to build the image; promote retrain candidate?; keys
  (ANTHROPIC_API_KEY, TELEGRAM_BOT_TOKEN + TLE_TELEGRAM_SEND=1); policy stubs (labels.py,
  serve/policy.py, rider/policy.py); weather data approval; CUDA torch for the RTX 3060.

## Phase 7 (remaining plans) — IN PROGRESS (user: "implement the other plans", 2026-11-27)
- User choices: product gaps, real map, data fixes + 2025 archive; integrator writes policy
  defaults; downloads approved: datameet stations.json, airport METAR (unused — weather not
  selected), CUDA PyTorch; promote retrained champion at the end.
- DONE + committed `398ba69`: default policies (labels: reported live / archive-with-time;
  overdue HOLD+WIDEN now+10; connection paired-history one-step; alert 5-min floor + 2 confirms),
  GeoStation/GeoRun contract, geo router slot. Suite 256 passed.
- C31 geo DONE (17 tests; datameet stations.json 1,864,683 B sha256 9bd5e1da…; BZA corridor 8/8
  coords; /geo/* routes). C32 changed pyproject to CUDA index cu132 (win only) → ALWAYS use
  `uv run --no-sync` until C32 finishes, or a 2.5 GB sync starts.
- C29 interrupted by usage limit (2026-11-27), resumed via SendMessage. If lost: `git diff 398ba69`
  shows its partial work in tle/ingest/validate.py, tle/features/build.py, jobs/.
- C30 DONE (product gaps + Map tab; data/rider.db persistence; demo URL
  `/?day=2026-11-20&t=20:30&paused=1&speed=60&train=12712`). C32 DONE: CUDA torch 2.15.0+cu132
  works on RTX 3060; seqnet_v2 (GPU, all 954k groups) test MAE 8.734 vs champion 8.830 (−1.09%,
  CI < 0), coverage 79.5%. Daily challenger switched to models/seqnet_v2 (jobs/daily.py,
  tle/ops/prospective.py). seqnet_v2_run1 gitignored. Finished-card tests: 143 passed.
- C29 DONE: spike/terminal_jump/time_inversion label rules (636 live, 353 archive), relabel run
  (pjay_live eligible 4,839,499→4,837,275; pjay_2025 0→16,275,706), disrupted= and
  archive_evidence= builder flags; ablation: archive +5.3% worse, disrupted +2.0% overall
  (−14% on disrupted runs) → champion recipe stays v2 live-only. Ran 2 h (orphaned duplicate
  run after the usage-limit cut; my stop attempt was permission-denied; it finished on its own).
- Committed `bd2cda9` (Phase 7 integration). Suite 294 py + 67 web.
- C33 DONE: retrain PROMOTED `models/lgbm_q_r20261127` (train 10-08..11-08, calib 11-10..16,
  holdout 11-18..24: MAE 8.9 vs v2 9.0 vs CF 14.1; coverage 79.0%; report
  reports/retrain_20261127T162216.md). Replay window now 2026-11-18..24 (still contains demo day
  11-20). demo_check updated (window, connection label "tight") → 56/56 PASS. DEMO.md updated
  (paused cue URL, Map tab, tight label + policy wording, promotion numbers). Browser-verified:
  cue URL opens paused with 12712 panel; Map tab shows 31 trains with OSM tiles.
- PHASE 7 DONE. Remaining for the user: GitHub/HF repo + push, Docker Desktop upgrade, API keys,
  weather (METAR approved but not selected). Seqnet_v2 is challenger, not champion (LightGBM kept
  for CPU serving + SHAP).
- Integrator next (C33): integrate, full suite, run jobs/retrain.py with C29's recommended config
  (PROMOTE), update docs/DEMO.md + jobs/demo_check.py to new champion numbers (connection label
  17215→12704 is now "tight" under the new policy), browser check, commit.

## Design doc sync (2026-11-28)
- `docs/system-design.html` updated to v2 "as built" (status section §00, built/changed/not-built
  pills, real holdout numbers, actual module tree, storage, /api/v1 routes, ladder DARK>60,
  seqnet instead of GNN, ablation outcomes, policy defaults, deployment status, open items).
  Republished to https://claude.ai/artifact/RBwVNy4FDnUqqMts8dBnca. NOT committed to git.

## Phase 8 live mode — IN PROGRESS (user approved 2026-11-28)
- Integrator wrote `tle/live/contract.py` + `tle/live/__init__.py`; board Phase 8 in docs/BOARD.md.
- Running agents (background): C34 RailRadar client+adapter, C35 budget+collector, C36 LiveEngine +
  live API mode, C37 web LIVE mode, C38 live scoring + current-champion scoreboard.
- If lost: re-read docs/BOARD.md scopes; check docs/handoffs/C34..C38.md for finished cards.
- ALL MERGED (C34–C39), see docs/BOARD.md Phase 8. Suite 382 py + 101 web, build OK,
  live browser check done without a key. Committed on branch `phase8-live-mode`.
- Run live: `uv run python -m tle.api --engine live` (+ `TLE_LIVE_COLLECT=1` to collect in-process)
  or `uv run python jobs/collector.py` separately (not both: shared budget file).
  Sandbox key config: TLE_LIVE_DAILY_BUDGET=20 TLE_LIVE_DETAIL_CAP=5 TLE_LIVE_HUBS=BZA TLE_LIVE_BOARD_MIN=60.
- 2026-11-28 REAL KEY (sandbox, 100/month; 98 left after 2 calls). .env limits lowered to
  TLE_LIVE_DAILY_BUDGET=3, TLE_LIVE_DETAIL_CAP=1, TLE_LIVE_HUBS=BZA, TLE_LIVE_BOARD_MIN=60.
  Real API findings: route times are full ISO +05:30; actualArrival exists; provenance values
  observed|predicted|None; route includes non-halts (12806: 123 rows, 25 halts); board stop.sequence
  == route sequence; quota headers as documented. FIX: adapter keeps halts only + new
  `tle/live/align.py` renumbers halts 1..N (= NTES: 12806 BZA 13) and borrows the latest NTES
  timetable for board-only runs; collector `_write` aligns before writing. Real e2e: 12806 at BZA
  +18 → NZD ETA 14:44 IST [14:34–14:59]. Suite 386 passed. Lake now holds 1 real live run.
- NEXT: push fixes to PR #4; sandbox can't run all day (100/month) → Developer plan for a demo.

## Live mode plan (2026-11-28)
- User: app must give TODAY's ETA, not replays. Plan in `docs/live-mode-plan.md`
  (RailRadar station boards + on-demand train live, quota-aware collector, LiveEngine with
  WallClock, LIVE UI mode, next-day NTES scoring of live forecasts, domain-shift guard).
- Blocked on user: RailRadar account + sandbox key (`RAILRADAR_API_KEY` in .env).
- Also found: Model performance page still shows lgbm_q_v2 numbers (stale after promotion).

## Next concrete step
After approval + key: build adapter (tle/ingest/railradar.py) with fixture tests.

## WIMT UI review (2026-11-28)

- Status: design review complete; implementation paused pending owner approval. Writer released. The previous writer also recorded release.
- Objective: audit the existing WIMT screens using ECC frontend-design-direction and propose major UI changes for owner review before implementation. Review and planning only.
- Git: local `main` at `8a3914d`, clean when checked. The requested private WIMT repository's `main` is `7c0aac8`, verified using authenticated GitHub metadata and `git ls-remote`. The workspace's configured remote has the former repository name.
- Checked: existing coordination and worktree state, WIMT repository identity and main commit, and local Vite mock entry point. Public GitHub lookup returned 404 for the private repository. `git diff --name-status HEAD origin/main -- web` showed only an added `web/vgfd.txt`; the web app source matches.
- Rendered review: Vite's mock app on port 5217 returned HTTP 200. Chrome captured home, selected train, map, connections and scoreboard at 1440×900, and home and selected train at 390×844. Train number 12747 returned its details in the mock UI. No uncaught browser exceptions on sampled paths. Desktop train table begins at y=937; mobile starts the corridor graphic at y=658 with 1,232 px of content in a 364 px scroll viewport. The mobile train table also scrolls horizontally.
- Proposal: make WIMT a search-first rail arrival board with Track, Stations and Connections as the primary navigation. Start with corridor train rows and a desktop detail pane/mobile full-page train view. Lead with the next stop, ETA window and report age. Keep Map and Line as alternate views with the same selection and compact replay controls. Move the hold simulator and model evaluation into a secondary Tools menu. Start replay paused with the date and IST visible. Train-number search already works by service day; train-name autocomplete beyond loaded corridor data needs a catalogue/search extension.
- Example and boundaries verified against `docs/DEMO.md`, `README.md`, `web/src/api/client.ts`, and `tle/serve/contract.py`. The docs show 12712 Pinakini SF Exp at 20:34 IST on 20 Nov with Vijayawada ETA 21:40 and an 80% window of 21:30–21:55. There is no live feed.
- Changes: `CHECKPOINT.md` only. No application edits, branch changes, commits or pushes. No test suite, hosted UI, real-lake replay, live feed or comprehensive accessibility checks run in this review. Temporary Vite PID 18748 was stopped and port 5217 was verified closed. Temporary Chrome session closed. No task processes remain.
- Next after approval: run `git status --short --branch` and `git diff`, confirm/reclaim writer ownership, then sketch the Track and selected-train views at 390×844 and 1440×900 from the proposal. The first implementation slice is the Track shell/search, train list, compact replay controls and next-stop summary.

### Owner feedback and revised direction

- Status: revised design proposal complete; implementation paused pending owner approval. Writer released.
- Owner rejected the arrivals-board idea, color direction and text-heavy presentation. Interpreted the feedback as a request to find a personal train quickly and make following it enjoyable. The new proposal supersedes the previous proposal above.
- Current local `main` remains `8a3914d`, with only the existing `CHECKPOINT.md` edit. Re-read the checkpoint and verified the released writer state and `git status --short --branch`. Previous app and mock checks remain historical.
- Revised proposal: one search entry point, then one colorful map focused on the selected train. Use cobalt for the route, mint and lilac for the landscape, and a small illustrated train that moves with replay. The selected station and expected arrival stay readable beneath the map. Keep replay date and mode visible, mark position between reports as approximate, and put the complete stop list one tap away. Existing lookup supports train number by day; train-name and origin/destination search need additional data/index work.
- Deliverable: generated preview-only UI concept at `C:\Users\Windows\.codex\generated_images\01a220cc-2a38-7511-848c-9892af471bc4\exec-37b702cf-4220-455b-a97c-4771730a8962.png`, reviewed for the planned copy, layout, colors and replay label. Illustration is schematic. The image is a design proposal and was not integrated into the app. No additional browser, build, accessibility or live-feed checks run. No task processes remain.
- Changes: checkpoint only in the repo. No application, backend, branch, remote or deployment changes.
- Next after approval: inspect `git status --short --branch` and `git diff`; confirm writer release and reclaim ownership. Build only the Find and Follow flow first, confirming the available search data and testing the small-screen layout. Use the revised direction above, rather than the superseded arrivals-board proposal.

### Minimal presentation alternatives (2026-11-28)

- Status: three minimal alternatives delivered for review. Implementation paused pending owner selection. Writer released. Owner rejected the generated illustrations and asked for professional, minimal alternatives that still show essential rider information. The illustrated direction is superseded.
- Worktree: local `main` at `8a3914d`; `git status --short --branch` showed only the pre-existing checkpoint edit. Previous writer released. No app edits, running processes, or approvals for implementation.
- Created the inline mobile comparison using the Pinakini replay. Arrival first, Route timeline and Stop picker share the same arrival estimate, report and schedule information. Preview source is `C:\Users\Windows\.codex\visualizations\2026\11\28\01a220cc-2a38-7511-848c-9892af471bc4\wimt-minimal-layouts.html`; the file exists and repo `git diff --check` passed.
- Checks: the Visualize renderer produced a standalone preview and Chrome verified all three variants at 320 px, Arrival first at 736 px, and light/dark appearance. Search match, no match, search-result selection, native disclosures, stop selection, carousel switching, and selection retention passed. No horizontal overflow or uncaught runtime exceptions on those paths. Renderer chart-only `--check` could not launch `python3` on Windows; the preview has no charts. Recovered the initial Chrome verification harness by inspecting the local iframe in the same process and using actual pointer input. Temporary Chrome profile closed. No app build, comprehensive accessibility, or connected API checks run.
- Decision proposed: Arrival first for the default tracking screen, with Route timeline behind View stops. Use Stop picker if choosing a different station is the primary workflow. Text and values are example replay data. The More about this trip sections show placement and descriptive copy only; no integration or alert sends.
- Changes: this checkpoint and the standalone inline visualization fragment outside the repo. No app, backend, branch, remote, or hosting changes. No task processes running.
- Next upon owner selection: `git status --short --branch` and `git diff`, confirm writer release and reclaim ownership, then use the chosen alternative for the Track and selected-train implementation. Preserve the plain-language arrival time, range, report age, and explicit replay mode.

### Implementation handoff (2026-11-28)

- Status: implementation plan and pickup prompt complete. Implementation is pending the owner's handoff to another agent. Writer released. No agent was dispatched in this turn.
- Owner requires every existing user-facing feature and UI behavior to remain available. Redesign the interface and interactions using the existing backend and contracts. The owner approved the interactive comparison with Stop picker selected. Treat Stop picker as the lead reference, with a simple timeline available under View stops.
- Base: local `main` at `8a3914d`, `origin/main` ref at `7c0aac8`; existing checkpoint edit only when rechecked. `git diff --name-status HEAD origin/main -- web` shows only `web/vgfd.txt`. No processes running.
- Deliverables: `docs/WIMT-UI-REDESIGN-PLAN.md` with Stop picker as the lead layout, a five-stage implementation sequence, 15 feature-parity rows, required skills and browser acceptance checks. Pickup prompt: `C:\Users\Windows\AppData\Local\Temp\wimt-ui-handoff-824e8cfec57b4e758015999670182f62\WIMT-UI-PICKUP.md`. The durable plan contains the repo, visual reference, and coordination pointers needed even if the temporary prompt is removed.
- Checks: code-based audit against `web/src/App.tsx`, `hooks.ts`, `types.ts`, `api/client.ts`, `views/`, `components/`, URL state, demo docs and CI. `npm.cmd test` in `web` passed 67/67 tests in 10 files. Plan formatting, 15 inventory entries, preview and pickup paths, and all four installed skill paths verified. Scope is documentation only. App build, real-lake, browser reimplementation, and hosted checks were not run. No processes remain.
- Changes: `CHECKPOINT.md` and `docs/WIMT-UI-REDESIGN-PLAN.md` in the worktree, plus the temporary pickup prompt. No product source changes, commits, pushes, or deployments.
- Next for the implementing agent: read the newest handoff and plan, run `git status --short --branch`, `git diff`, and `git worktree list`, confirm writer release, then reclaim ownership and start the plan's baseline and parity audit.

### Implementation (2026-11-28) — IN PROGRESS
- Writer: Claude Code session (this one) claimed ownership. Branch `codex/wimt-ui-refresh` from `main` 8a3914d (carries the uncommitted checkpoint + plan doc). Scope: web/ UI only per docs/WIMT-UI-REDESIGN-PLAN.md.
- Baseline (before edits): `npm.cmd test` 67/67 in 10 files; `npm.cmd run build` OK (no tracked file churn). Mock UI captured at 390x844 + desktop (old: Rail ETA header, Corridor/Map/Connections/Scoreboard tabs, big replay panel holding the train search; mock replay opens 08:00 20 Nov). Added `.claude/launch.json` entry `wimt-web-mock` (Vite mock, port 5217). Lake API preview `tle-api-lake` (port 8000) still running from earlier.
- Design decisions: routes `#/`=Track (new default), `#/line` (+alias `#/corridor`)=Explore line, `#/map`=Explore map, `#/connections`, `#/hold` (+`#/tools`)=Tools hold simulator, `#/scoreboard`=Tools model performance. Old URLs/query keep working. Times stay 24 h IST (formatIST unchanged). Tokens: neutral paper/ink + one cobalt accent; delay/tier/connection colours unchanged in meaning.
- Milestone (shell + Track): new/changed files so far — `web/src/App.tsx` (WIMT header, Find a train, Track/Explore/Connections/Tools nav, sub-navs, station-arrivals picker, latest-lookup guard, skip-link hash guard), `web/src/lib/route.ts` (+`route.test.ts`), `web/src/components/ReplayBar.tsx` (compact status + "Replay controls" disclosure; search moved out), `web/src/components/TrainFinder.tsx` (new), `web/src/components/RunPanel.tsx` (Stop picker, selected-stop summary, last report/estimated position, View stops timeline, Compare times table, Trip tools disclosures), `web/src/views/TrackView.tsx` (new), `web/src/views/HoldView.tsx` (new; hold simulator moved out of the corridor page), `web/src/views/CorridorView.tsx` + `MapView.tsx` (explore grid, summary prop), `web/src/stationNames.ts` (names via existing /geo/stations), `web/src/styles.css` (new tokens/shell/Track styles; legacy dark replay + in-bar search CSS removed), `web/index.html` (title, no external web font).
- Verified so far (mock, Vite 5217): tsc clean; Track renders at 1440x900 and 390x844 (no horizontal overflow); deep link `?train=12719` opens the train; timeline pick closes the list and focuses the summary; selection stays on the chosen stop while the replay plays; URL keeps syncing.
- Milestone (secondary surfaces + QA, 2026-11-28): Explore line/map in a side-by-side grid at ≥1100 px (details sticky), station-arrivals picker in the Explore bar, StationBoard keyed by station (no stale board on switch) and shows names, Tools → Hold simulator/Model performance sub-nav, chat intro copy says replay/sample, explain dialog titled "Why this time?", control borders raised to 3:1, mobile marker tap reveals the train panel once its data loads. Docs: `docs/DEMO.md` navigation/cues, `README.md` architecture line. Evidence screenshots: `docs/qa/wimt-ui-redesign/` (13 files).
- QA results so far: `npm.cmd test` 70/70 (11 files; +3 route tests); `npm.cmd run build` OK; lake API (8000, serves rebuilt dist) `demo_check.py` 56/56 PASS; real-lake 12712 at 20:30 → BZA Expected 21:40, 21:29–21:55, sched 21:35, carry-forward 22:09; 17215→12704 at BZA = Tight, 25 past days 92%. Mock: alerts subscribe/unsubscribe, leave-by toast + unread count, explain dialog Esc returns focus, chat Enter send, passenger report (Unverified), pickup + SIMULATION food, hold HYPOTHETICAL, cancelled 12715 state, map station marker → board. Widths 320/390/768/1440: no page-level horizontal overflow on any route.
- Status: IMPLEMENTATION COMPLETE, uncommitted (owner asked for no commit). Writer released by this session.
- Final checks: `npm.cmd test` 70/70 (11 files); `npm.cmd run build` OK (dist rebuilt; lake API on 8000 serves it); `git diff --check` clean; `web/tsconfig.tsbuildinfo` build churn reverted; no changes under tle/, models/, jobs/, pyproject, web/package*.json. Evidence: `docs/qa/wimt-ui-redesign/` (13 screenshots, `evidence.json` passes frontend-design-direction `check-evidence.js`, `PARITY.md` 15-row checklist).
- Not verified: forced network failure on search, replay-session error banner, WebGL→SVG map fallback, OS reduced-motion emulation, screen reader. Times remain 24-hour IST.
- Running: lake API preview `tle-api-lake` (port 8000) left running for the owner. Mock Vite `wimt-web-mock` (5217) stopped at hand-off.
- Next: owner review in the browser; then commit on `codex/wimt-ui-refresh` if approved (remote is still named TLE-OLS; nothing pushed).

## UI simplification (2026-11-28, branch claude/ui-design-simplification-33212a, base e1f99ec)
- Goal (user): far less text, minimal straightforward UI; Live/Replay bars were too complicated.
- Done (uncommitted): one-row session strip (`LiveBar.tsx`, `ReplayBar.tsx`): Live = tag, day, clock, conn dot,
  "Past days"; warning line only on no-key/limit. Replay = tag, day select, clock, play, speed select, slider.
  Header lost the duplicate "Find a train" button; theme is icon-only; footer one line. Track list rows are
  "A → B / delay / ETA"; train panel shows a big ETA, "Likely lo–hi", "N min later · Sched."; dropped
  carry-forward/reasons/table note; tool labels shortened. CSS appended at end of styles.css ("minimal pass").
- Checks: `npx tsc -b` clean; `npx vitest run` 101 passed (LiveBar tests updated). Browser-checked replay
  desktop+phone, live, live-exhausted via `?mock=live*`; no console errors.
- Pass 2 (same day): Explore line/map — one-line headers, legends folded under "Key", short empty states;
  Connections — one-line intro, no timeline caption/explanation paragraph; Hold — "What-if" pill, no
  "Binding constraint" column; Model performance — three headline figures, one table, rest under "More detail".
  Restored .speeds CSS (pass 1 had removed it; minute pickers rely on it).
- Checks after pass 2: tsc clean; vitest 101 passed; browser-checked every tab at 1280 and 375.
- Committed 3b18a40, PR Adeel0-0/WIMT#6 (Auto-fix on).
- Pass 3: Noto Sans (UX4G, @fontsource-variable/noto-sans 5.3.0, bundled); Track search card centred with the
  corridor list folded inside (fold state kept in TrackView so it survives the move aside); colour/weight
  hierarchy (accent train no + ETA, delay tones via lib/time.ts delayTone: <=5 ok, <=30 late, >30 very late);
  no-ETA trains show one reason line, not a banner + repeat. tsc clean, vitest 101 passed, vite build ok.
- Not done: nothing committed.

## Live + replay on one server (2026-11-28, branch claude/agitated-einstein-2ba2c3, base 95756f1)
- Goal: one `tle.api` process serves the LIVE app at `/` and the dataset REPLAY app at `/replay/`.
- Done: `TLE_ENGINE=live+lake` (`--engine live+lake`). `create_app(engine, replay_engine=...)` mounts a second
  `create_app(<replay engine>)` at `/replay` (own SessionManager: seek/pause/speed allowed there, 409 on live).
  Mounted-app lifespans do not run, so the parent lifespan loads the replay engine
  (`LiveEngine.replay_engine()` = shallow copy of the live base LakeEngine sharing model/issuer/graph/ledger)
  and flushes each ledger once. `/replay` 307 -> `/replay/`. `/mode` replay_url = TLE_REPLAY_URL or "/replay/".
  Web: `apiBase(location.pathname)` in `client.ts` (/replay/ -> /replay/api/v1); Vite `base: "./"` + dev proxy
  for /replay/api. launch.json `tle-api-both`; deploy README/env.example/hf-space README/start.sh updated.
- Memory (Windows working set, real lake, fresh process each): live alone ~0.21 GB; lake alone ~2.3-2.4 GB;
  live+lake shared ~2.65-2.83 GB; live + separate LakeEngine ~2.34-2.41 GB. Replay LakeState (66k runs,
  2026-11-17..24) dominates; model/issuer are tens of MB, so sharing saves load time (~1 s) and keeps one
  model/ledger, not RSS (the separate case measures lower; likely allocator reuse after the issuer load).
- Checks: `uv run --no-sync pytest -q` 377 passed 1 skipped; `npm --prefix web test` 103 passed (16 files, incl. new client.test.ts); `npx tsc -b`
  clean; `vite build` ok (index uses ./assets). Browser: live app at /, "Past days" -> /replay/, replay
  API/SSE/PATCH all under /replay/api/v1, hash routes + lazy Map chunk OK, no console errors.
- Env note: in a fresh Windows worktree `core.autocrlf=true` + `*.txt text` checks out models/*/model_q*.txt
  with CRLF and LightGBM hard-aborts (pytest exits 127 at test_load_engine_live_never_crashes). Fix
  locally by copying LF files from the main checkout; proper fix = `.gitattributes` `models/**/*.txt -text`.
- Follow-up (same day): replay strip links back to Live (`/mode` live_url="/" on the /replay app only;
  ReplayBar "Live" link). `.gitattributes` `models/**/*.txt -text` so checkouts keep LightGBM files LF.
  Fixed flaky test_both_replay_seeks_live_409 (clock ticks µs between seek and pause; CI failed on it).
  Checks: pytest 377 passed 1 skipped; vitest 105 passed; tsc clean; vite build ok; browser Replay->Live->Past days.

## unslop skill + UI pass (2026-11-30, branch claude/unslop-project-impl-471d6e, base 25a77fd) - COMPLETE, PR requested 2026-12-01
- Objective (user): use https://github.com/heydamir/unslop and implement it in this project only.
- Writer released. User asked on 2026-12-01 to push and open a PR. No processes left running.
- Skill: copied from commit 620163e to `.claude/skills/unslop/` with its CC BY 4.0 LICENSE (keep the credit).
  Not installed as a plugin; ~/.claude untouched. Scripts reviewed, not run (they need Playwright/ffmpeg).
- Audit verdict: LIGHT slop -> polish mode. Palette, Noto Sans, layout, features and section order kept.
- Direction: Product = when a train will reach your stop, with a likely range. Character = exact, steady,
  plain-spoken. World = station timetables and track diagrams. Moments = the large ETA; the corridor line.
  Signature = the freshness marker.
- `web/src/styles.css` (values changed in place, no new override layer): weights 8 -> 400/500/600; shorter rem
  size scale, SVG text >= 11px; no uppercase/tracked labels; negative tracking only on the two large
  figures; inert "wdth" settings removed; radii card 12 / control 8 / tag 6 (no pills); coloured edge
  stripes -> hairlines; neutral shadow; one easing; padding/margin/gap/min-height on the 4px grid (2px nudges
  and centring values kept); Connections fields on one row at >= 1180px; map/key aligned to the heading.
- TSX: shared `Chevron` in `components/bits.tsx` for every disclosure (Key and More detail had no arrow);
  16px header icons; "Report what you see", "Simulation"; no period on short one-line strings.
- Kept on purpose: connection glyphs incl. "!" and "?" (non-colour cue, tested), live-dot pulse (really live),
  dashed what-if box, accent train numbers (owner's earlier choice).
- Checks: `npx tsc -b` clean; `npx vitest run` 105 passed (16 files); `npx vite build` ok; browser (sample
  data): Track, Line, Map, Connections + result, Model performance at 1440 light; Hold + result at 1440 dark;
  Track at 375 light and dark; no sideways scroll on any route at 360 and 375 with <details> open. Fixed on
  the way: 4px extra button padding had wrapped the phone header. Console: only the expected /healthz 500s (no API).
- Not checked: live-mode strip, chat, alerts, toasts, explain dialog, the real API, 768px, screen reader.
  Python tests not run (no Python changes).
- Not in the PR: untracked `.agents/skills/unslop/` (identical copy made 2026-12-01 outside this session; left alone).
- Next: CI and owner review of the PR from this branch.
