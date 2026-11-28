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

## Next concrete step
User decisions listed under Phase 6/7 (GitHub + HF repo, keys, Docker upgrade, weather).
