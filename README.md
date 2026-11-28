# Rail ETA: stop-level train arrival forecasts for Indian Railways

Rail ETA predicts when a specific Indian train will arrive at each of its upcoming stops. It
also gives an 80% arrival window and says how old the evidence behind each forecast is. The
forecast is revised every time a new station report arrives, and it is always compared with
the obvious baseline: *the train keeps its current delay* (carry-forward). The data is public
NTES-derived history (pjay-in, CC BY 4.0). The product replays **held-out past days** through
the same point-in-time engine a live feed would use. There is no live Indian feed. On top of
the forecasts sit a corridor view (Vijayawada/BZA), a "what if this train is held" network
scenario, a connection checker, alerts, a chat assistant and a few rider tools.

Demo cue sheet: [`docs/DEMO.md`](docs/DEMO.md). Design: [`docs/system-design.html`](docs/system-design.html).

---

## Headline results

All numbers are on **held-out test days 2026-11-14 to 2026-11-23** (10 service days, never used
for training or calibration). That is **1,893,489 forecasts across 15,592 runs**, every train in
a 20% random sample of runs, at horizons up to 180 min. Source:
[`reports/scoreboard_v2.md`](reports/scoreboard_v2.md) (champion `models/lgbm_q_v2`).

| What | Result | Baseline | Where it is defined |
|---|---|---|---|
| Arrival-time MAE, all horizons | **8.8 min** | carry-forward 14.0, historical recovery 12.1, schedule 45.1 | scoreboard_v2 "Overall" |
| Paired improvement over carry-forward | **−32% (0–15 min) to −39% (60–90 min)** | same rows, 95% CI from resampling whole days; every CI < 0 | scoreboard_v2 "paired" |
| 80% window coverage | **79.1–80.5% in all 15 freshness × horizon cells** | nominal 80% | scoreboard_v2 "Window coverage by freshness and horizon" |
| Median window width | 8.8 min (0–15 min ahead) to 35.6 min (90–180) | — | scoreboard_v2 "Window coverage" |
| Bias | −1.9 min (forecasts slightly early on average) | carry-forward −5.3 | scoreboard_v2 "Overall" |

**Definitions.**
- *Label*: a **station-reported** actual arrival (`arrival_reported = true`). NTES-filled
  estimates are never labels (placeholder policy in `tle/ingest/labels.py`).
- *Forecast*: issued at each reported event, using only observations available by then. We
  assume a 2-min reporting lag: an event is usable once `occurred_at + 2 min ≤ issue time`.
- *Error* = predicted − actual arrival, in minutes.
- *Carry-forward ETA* = scheduled arrival + the delay at the last report.
- *Coverage* = share of actuals inside the [q10, q90] window.
- *Split*: train 10-08..11-04, calibration 11-06..11-12, test 11-14..11-23, chronological by
  origin service date, with a gap day between blocks.
- *Freshness* (age of the last report): FRESH ≤ 15 min < AGING ≤ 45 < STALE ≤ 60 < DARK. A DARK
  forecast shows no ETA, only carry-forward.

### Evidence-age stress test (v1 vs v2)
The test forecasts were rebuilt as if the latest report were *N* minutes old with nothing newer.
Targets the train had already reached by then are dropped (up to 26% at 30 min). The model and
the scoring stay fixed. Sources: [`reports/lag_stress.md`](reports/lag_stress.md) (v1) and
[`reports/lag_stress_v2.md`](reports/lag_stress_v2.md) (v2).

| evidence age (min) | 0 | 2 | 5 | 10 | 20 | 30 |
|---|---:|---:|---:|---:|---:|---:|
| v1 coverage of 80% window | 80.9% | 79.7% | 77.7% | 74.9% | 70.8% | **67.7%** |
| v2 coverage of 80% window | 79.9% | 79.7% | 79.5% | 79.2% | 79.9% | **79.2%** |
| v2 MAE (carry-forward MAE) | 8.8 (14.0) | 8.8 (14.0) | 8.9 (14.1) | 9.3 (14.7) | 10.1 (15.9) | 10.9 (17.2) |

v1's point accuracy held up, but its windows were too narrow on stale evidence (only 58% coverage
in the 0–15 min bucket at a 30-min age). v2 was trained with randomly aged evidence plus an
`evidence_age_min` feature, and calibrated per horizon × freshness. That keeps coverage near 80%
at every age (75.8% in that worst cell). MAE is unchanged.

### Negative result: corridor context does not earn its place
We added nine point-in-time "network" features, such as the train ahead and corridor delay
([`reports/ablation_v3.md`](reports/ablation_v3.md)). They moved MAE from 8.830 to 8.819
(−0.13%; the CI is below 0 but the gain is negligible). The best subset, "a train ahead within
20 min", gained −0.8%, and the high-network-delay subset was not significant. **The champion uses
own-train features only.** The context code is kept for explanations and the hold scenario.

### Challenger: neural sequence model (shadow only)
`models/seqnet_v1` (GRU history + causal Transformer over the remaining stops) scores MAE **8.76
vs 8.83** (−0.8%, CI −0.09..−0.04 min), coverage 79.5%, and 7.6% vs 8.3% large revisions
([`reports/seqnet_v1.md`](reports/seqnet_v1.md)). It was trained for 35 min on CPU on 400k groups
under a time budget, and its validation loss was still falling. It is **not served**: the
LightGBM champion is cheaper and gives per-forecast contributions.

---

## Architecture

```
HF dataset (pjay-in, NTES-derived)
   │  tle ingest  (stream from hf://, validate, quarantine)
   ▼
Event lake  data/lake  (append-only parquet: observation / actual / schedule_rev / exception)
   │  tle.features.build  (point-in-time examples, evidence age, hist priors from TRAIN days)
   ▼
Models  models/lgbm_q_v2  (LightGBM q10/q50/q90 of the residual → monotone → conformal by horizon × freshness)
   │                         models/seqnet_v1 (shadow)
   ▼
Serving  tle/serve  (LakeEngine: one Clock for replay/live, same feature code as training,
   │                 freshness ladder, overdue policy, write-once forecast ledger)
   ▼
API  tle/api  (FastAPI + SSE replay sessions)  ──►  web/  (React "WIMT": Track with stop picker,
                                                      Explore line/map, connections, Tools: hold + scoreboard)
Rider services  tle/rider  (connections + paired history, alerts, chat tools, crowd, handoff)
Network  tle/network  (segment graph 8,612 nodes / 32,173 edges; event-graph hold scenario)
```
Full HLD/LLD: [`docs/system-design.html`](docs/system-design.html). API shapes: [`docs/api-schemas.json`](docs/api-schemas.json).

## Repo map

| Path | What |
|---|---|
| `tle/core` | clock, ids, schema, time utils |
| `tle/ingest` | adapters (pjay, iitkgp, datameet), validation, **label policy** |
| `tle/lake` | lake writer / reader / manifest |
| `tle/features` | feature contract, point-in-time builder, history priors, context features |
| `tle/models` | baselines, LightGBM quantiles, conformal calibration, ordering, seqnet |
| `tle/eval` | metrics + report renderer |
| `tle/network` | segment graph, delay propagation, hold scenario |
| `tle/serve` | LakeEngine, issuer, explanations, ledger, **overdue policy**, FakeEngine |
| `tle/api` | FastAPI app, replay sessions, SSE, routes |
| `tle/rider` | connections, paired history, alerts + Telegram adapter, chat agent, crowd, handoff, **rider policy** |
| `jobs/` | train, stress test, ablation, seqnet, hold demo, serve smoke, `demo_check.py` |
| `web/` | Vite + React + TS app (mock mode built in) |
| `reports/` | every scoreboard / stress / ablation report quoted here |
| `docs/` | BOARD (agent board), handoffs, data sources, design, DEMO |
| `outreach/` | draft emails to data providers (not sent) |

## Quickstart

Python 3.12 with [uv](https://docs.astral.sh/uv/); Node 20+ for the web app. On Windows, prefix
Python commands with `PYTHONIOENCODING=utf-8`.

```bash
uv sync                                                   # install
# 1. ingest: streams the public HF dataset into data/lake (~3 min, no bulk download)
uv run tle ingest pjay --variant pjay_live \
    --path hf://datasets/pjay-in/indian-railways-delays/data --chunk-files 10
uv run tle audit --source pjay_live                       # -> data/lake/audit/pjay_live-lake.md
# 2. features v2 (20% run sample, aged evidence) + network graph
uv run python -c "from pathlib import Path; from tle.features.build import build_all; build_all(Path('data/lake'), 'pjay_live', version='2', sample_runs_frac=0.2, age_max_min=60)"
uv run python -c "from pathlib import Path; from tle.network.graph import build_segment_graph, save_graph; n, e = build_segment_graph(Path('data/lake'), 'pjay_live'); save_graph(n, e, Path('data/lake'))"
# 3. train + score (~7 min CPU) -> models/lgbm_q_v2, reports/scoreboard_v2.md
uv run python jobs/train.py --features-version 2 --feature-set own --out models/lgbm_q_v2 --report-name scoreboard_v2
uv run python jobs/lag_stress.py --model models/lgbm_q_v2 --features-version 2 --out reports/lag_stress_v2.md  # optional
# 4. serve (replays the held-out test days; web/dist is served at /)
uv run python -m tle.api --engine lake                    # http://127.0.0.1:8000  (--engine fake needs no lake)
uv run python jobs/demo_check.py --base http://127.0.0.1:8000   # rehearse the demo beats
# 5. web dev
cd web && npm install && npm run dev                      # :5173, proxies /api to :8000
npm run dev:mock                                          # no API needed (built-in sample data)
npm run build                                             # -> web/dist
# tests
PYTHONIOENCODING=utf-8 uv run pytest -q                   # 233 Python tests at the end of Phase 5
cd web && npm test                                        # 45 web tests
```
The LakeEngine needs about 3 GB RAM and warms up in about 3 s. When building on a shared
machine, set `POLARS_MAX_THREADS=4`.

## Data sources, licenses, attribution

| Source | License | Used for | Status |
|---|---|---|---|
| [pjay-in/indian-railways-delays](https://huggingface.co/datasets/pjay-in/indian-railways-delays) (NTES-derived), folder `data/` | **CC BY 4.0** | all training, calibration, test and replay data (service dates 2026-10-07..11-25; 389,024 runs, 10,969 trains) | ingested |
| same, `2025-02-08_2026-02-07` | CC BY 4.0 (derived from an MIT Kaggle set) | nothing yet: 0% label-eligible under the current label policy | ingested, unused |
| IIT Kharagpur RSTGCN archive (Sep 2024) | CC BY-SA 4.0 per the datahubkgp catalogue (none on GitHub) | adapter written | not ingested |
| [datameet/railways](https://github.com/datameet/railways) | CC0 | adapter written (station coordinates) | not ingested; the map is a schematic |
| OpenStreetMap | ODbL | planned track geometry | not used |

Attribution: *Train running data: pjay-in/indian-railways-delays (NTES), CC BY 4.0.* The web
app shows it in the replay bar, the footer and the scoreboard. NTES and other apps are **not
scraped**. Details and provenance caveats: [`docs/data-sources.md`](docs/data-sources.md).

## Honest limitations

- **No live feed.** pjay-in publishes each day after the runs end, so "live" means *replay of a
  held-out day* through the same clock and point-in-time rules. A permitted live provider
  (RailRadar / CRIS) is in outreach drafts only.
- **The 2-min reporting lag is assumed**, not measured. The data has no availability timestamp
  per report.
- **Exceptions.** Cancelled, diverted and incomplete runs (~5.6%) are excluded from training and
  scoring. At serve time only cancelled/diverted are acted on.
- **Two months of data only (Oct–Nov 2026), and only 10 test days.** There is no fog season
  (Dec–Jan), no monsoon and no rolling-origin folds yet. Weather fusion was not built.
- **The label policy is a placeholder** (station-reported arrivals only). That excludes
  stations that never report and makes the 2025 archive unusable.
- **Context and graph features were not adopted** (see the negative result above). The hold
  scenario is a transparent rule-based model (minimum run, dwell and headway rules). It is
  labelled HYPOTHETICAL and is not a dispatch tool. Its knock-on deltas are roughly an upper
  bound.
- **For a single train, the window stays wide rather than growing.** Calibration on stale
  evidence is shown across the test set (stress test above). On one train going quiet, the
  window stops narrowing and then the ETA is withdrawn at DARK (>60 min); it does not balloon.
- **Connection labels come from margins.** When paired history exists it is shown next to the
  label (for example "at risk" with 23/25 past days made). There are no labelled transfer
  outcomes, so no Brier score.
- **Chat needs `ANTHROPIC_API_KEY`** (503 without it), and **Telegram alerts need
  `TELEGRAM_BOT_TOKEN` + `TLE_TELEGRAM_SEND=1`**. Neither was exercised with real keys.
- **The cab/food handoff is simulated** (a deep link plus a signed mock webhook; no order is
  placed). Crowd reports are in-memory and never used as labels.
- **Map**: a schematic corridor, not geographic (station coordinates not loaded).

## Where your decisions are

Each of these is a 5–10 line function with the trade-offs written in its docstring. The code
around them calls them and never overrides them.

| Decision | File | Placeholder today |
|---|---|---|
| Which actual times count as labels | [`tle/ingest/labels.py`](tle/ingest/labels.py) `label_eligible_expr` | station-reported arrivals only |
| What a rider sees when the ETA has passed with no arrival report | [`tle/serve/policy.py`](tle/serve/policy.py) `overdue_policy` | hold the ETA, mark overdue, push the window's upper edge to now + 5 min |
| Connection thresholds (comfortable / tight / at risk / missed) | [`tle/rider/policy.py`](tle/rider/policy.py) `classify_connection` | worst ≥ 10 comfortable, ≥ 0 tight, < 0 at risk; best < 0 missed |
| When an ETA-change alert fires | [`tle/rider/policy.py`](tle/rider/policy.py) `alert_should_fire` | threshold + confirmations |

Project log: [`CHECKPOINT.md`](CHECKPOINT.md), [`docs/BOARD.md`](docs/BOARD.md), [`docs/handoffs/`](docs/handoffs/).
