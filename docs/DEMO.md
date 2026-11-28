# Demo cue sheet (3 minutes)

This follows the research brief's §7 "Three-minute judging sequence". Every fact below was
checked against the real-lake API (`LakeEngine`) on 2026-11-27, first with champion `lgbm_q_v2`
and again after promoting `lgbm_q_r20261127` (all forecast beats stayed within ±2 min). Re-check
them all with one command before you present:

```bash
uv run python -m tle.api --engine lake                         # terminal 1 (warm-up ~3 s)
uv run python jobs/demo_check.py --base http://127.0.0.1:8000  # terminal 2: 56 checks, must be all PASS
```
If a check fails, do not quote that beat's numbers from this sheet. Read the live screen instead,
or drop the beat.

---

## Which route we are on (say this first)

| Route | Status | What it needs |
|---|---|---|
| **A. Indian live** | **Not available.** We have no permitted live provider. pjay-in publishes each day only after the runs end. | A licensed feed (RailRadar paid tier / CRIS). Outreach is drafted in `outreach/`, not sent. |
| **B. Reproducible replay** | **This is the demo.** We replay **Friday 2026-11-20**, a held-out test day the model never trained or calibrated on (the current champion's holdout is 2026-11-18..24). | Nothing; it is deterministic. |

Say it plainly: *"This is a replay, not live. The data is NTES history published by pjay-in
(CC BY 4.0). The engine only sees reports that were available at the replay instant, the same
way a live feed would reach it."* The replay status line under the header always shows the **REPLAY** tag, the date and the IST clock.

## Setup (before the judges arrive)

1. Start the API with the lake engine. Run `demo_check.py`; it must show all PASS.
2. Open **http://127.0.0.1:8000/?day=2026-11-20&t=20:30&paused=1&speed=60&train=12712**
   (the API serves the built `web/dist`). It opens **paused at 20:30 IST** on **Track** with
   12712 already open; press **Play** beside the clock when you want it to move. Day, speed and
   the time scrubber are under **Replay controls**.
3. Navigation (WIMT UI): **Track** `#/` (find a train, pick a stop under **Check arrival at**),
   **Explore** `#/line` (corridor line) and `#/map` (same trains on a geographic map; track drawn
   as straight lines between stations), **Connections** `#/connections`, and **Tools** with
   **Hold simulator** `#/hold` and **Model performance** `#/scoreboard`. Old `#/`, `#/map`,
   `#/connections` and `#/scoreboard` links still work.
4. The corridor is the BZA (Vijayawada) corridor: NDD · TDD · EE · **BZA** · TEL · BPP · CLX · OGL.

All times on screen are IST (UTC+5:30). The scrubber covers the current IST day.

| Cue | IST | UTC | Screen |
|---|---|---|---|
| 1 | 20:34 | 15:04Z | Track, 12712, stop **BZA** |
| 2a | 20:38 → 20:45 | 15:08Z → 15:15Z | same train, then Trip tools → "Why this time?" |
| 2b | 21:00 | 15:30Z | Connections; Tools → Hold simulator on 12704 |
| 3 | 21:20 → 21:35 → 21:45 | 15:50Z → 16:05Z → 16:15Z | Track, 12704 |
| 3 reveal | 21:55 | 16:25Z | 12712 + connection |
| 4 | — | — | Tools → Model performance; error case at 17:15 / 18:50 IST (11:45Z / 13:20Z) |

---

## 0:00–0:40 · One held-out run: schedule vs carry-forward vs model

**Clock 20:34 IST (paused).** On **Track**, 12712 Pinakini SF Exp is open (or type 12712 in
**Find a train**; on **Explore → Line** it is the train between BPP and TEL in the "up" lane).
Under **Check arrival at**, choose **Vijayawada (BZA)**: the large time is the model estimate
and the line below it is the window. **View stops → Compare times** shows the full table with
schedule, "If the delay continues" (carry-forward), model and actual:

| | BZA arrival |
|---|---|
| Schedule | 21:35 |
| **Carry-forward** (the train stays 34 min late) | **22:09** |
| **Model** | **21:40, window 21:30–21:55** |
| Freshness | **AGING**: last report "Left BPP 34 min late at 20:14", 20 min ago |
| Actual | hidden (not yet reported) |

Say: *"Carry-forward says 22:09. The model says 21:40. It has learned that this train usually
makes up time before Vijayawada. The window is an 80% range, and the badge says the evidence is
20 minutes old."*

## 0:40–1:20 · Advance past a real observation

**Press play at 10× (or scrub) from 20:34 to 20:45.**
- At **20:35** the report "Reached NDO 35 min late at 20:33" becomes usable (we assume a
  2-min reporting lag). The badge turns **FRESH**. BZA becomes **21:39, 21:29–21:52**.
- At **20:37** "Left NDO 35 min late at 20:35" arrives. The window becomes **21:30–21:51**.
- Open **Trip tools → Why this time?** and click **What moved this estimate**. The top contribution is `hist_delta_med` **−22.5 min**: on its
  training-day history this train gains about 25 min before BZA. Next come the target-delay
  prior (−5.2) and current delay (−3.8). Read the note aloud: *contributions explain the
  estimate; they are not confirmed causes.*

**Changed transfer margin (clock 21:00).** Open **#/connections**. Inbound **17215** (MTM–DMM
Exp) at **BZA**, onward **12704** Falaknuma SF Exp, walk **10 min**:
- **Tight.** Margins **−14.9 / +15.0 min** (on margins alone: at risk), tier AGING. Below it:
  "Based on 25 past days: 92% made it" (23/25, training days only).
- The 17215 report "Left GDV 9 min late at 20:39" moved the margins from −16.9/+15.4 (before
  20:41) to −14.8/+14.4.
- Say: *"Today's margins alone say at risk. With 10 or more past days for the same two trains,
  history may move the label one step — 23 of 25 lifts it to tight. History never turns a miss
  into a make. The rule is a policy in `tle/rider/policy.py`."*

**Network what-if (optional, ~10 s; clock 21:00–21:30).** In **Tools → Hold simulator** (`#/hold`), hold **12704 at BZA for
15 min**:
- 20806 BZA departure **+15** (headway behind 12704)
- 07027 **+10** (headway behind 20806)
- The large **HYPOTHETICAL** stamp is part of the message. It is a rule model (minimum run,
  dwell, headway), roughly an upper bound, and not a dispatch decision.
- Before 21:00 the snapshot differs and 07027 shows +13 to +15. Run the hold at 21:00 or
  later.

## 1:20–2:00 · Missing / stale updates, then the reveal

Open **12704** (GNT → BZA). Its last report is "Left GNT at 20:31", and nothing more arrives
until it reaches BZA. **Scrub:**

| IST | Tier | BZA shows |
|---|---|---|
| 20:40 | FRESH | ETA 21:33, window 21:20–21:43 |
| 20:55 | AGING | same |
| **21:20** | **STALE** (49 min old) | ETA 21:33 kept, window 21:20–21:43 (22 min wide; it does **not** narrow as the train gets closer) |
| **21:35** | **DARK** (>60 min) | **No ETA.** Only carry-forward 21:41, grey marker. |
| 21:45 | FRESH | "Reached BZA 21:39" |

Say: *"When the data stops, we don't invent progress. The window stops shrinking, then we
withdraw the ETA and say why."* Be accurate: for a single train, the window **holds its width**
rather than visibly growing. The calibration-under-staleness evidence is the stress test in
beat 4.

**Reveal at 21:55** (all of these become visible only after their report time + 2 min):
- **12712 arrived BZA 21:33.** That is inside the 21:30–21:51 window. The model was 6.5 min off;
  carry-forward was **37 min** off.
- **Connection:** 17215 arrived 21:26 and 12704 left **21:51**, so it was **made with 15 min
  to spare**. But 12704 left **3 min after** the late edge of its departure window (21:48). Say
  so: that window missed.

## 2:00–3:00 · Held-out results, with an error case

Open **Tools → Model performance** (`#/scoreboard`, from `reports/scoreboard_v2.md`; definitions are on the page and in
`README.md`):
- Test days **2026-11-14..23**: **1,893,489** forecasts, **15,592** runs, station-reported arrivals only.
- **MAE 8.8 min vs carry-forward 14.0.** Paired by horizon: −32% (0–15 min) to −39% (60–90 min).
  The 95% CI comes from resampling whole days and is below 0 in every bucket.
- **80% window: 79.1–80.5% coverage in every freshness × horizon cell.** Median width 8.8 min
  (0–15 min ahead) to 35.6 min (90–180).
- **Since then:** a rolling retrain on fresher days was promoted only after it passed the gate
  (`reports/retrain_20261127T162216.md`): holdout 2026-11-18..24, MAE **8.9** vs 9.0 (v2) vs 14.1
  (carry-forward), coverage 79.0%. On the first never-seen day (2026-11-24) the frozen v2 scored
  8.81 vs 13.92 (`reports/prospective/summary.md`).
- **Stress test:** with evidence aged up to 30 min, v1's coverage fell to **67.7%**. v2 (trained
  on aged evidence, calibrated per freshness) holds **79.2%**. MAE is unchanged.
- **Negative result:** corridor context features improved MAE by only 0.13%, so they were not
  adopted. The neural challenger is 0.8% better and runs in shadow only.

**Error case (published on purpose).** Scrub to **17:15 IST** and click **20708 Vande Bharat**
(VSKP → SC, approaching EE):
- At **16:55**, evidence was FRESH: "Left RJY 23 min late at 16:53". The model said EE **17:57,
  window 17:51–18:07**; carry-forward said 18:07.
- It **arrived EE at 18:42**, 34 min after the window closed. The model (45 min off) was
  **worse than carry-forward** (35 min off), because it expected the usual small recovery.
  Instead the train lost 35 min on RJY→EE with no intermediate reports. We do not know why: the
  data has no cause field.
- What the interface did: STALE at 17:40, then at **18:00 DARK, ETA withdrawn** ("Last report … min ago: too old for an ETA").
- After the EE report it re-forecast BZA at **19:22–19:39**, and the train arrived **19:25**.

If time permits: *"A live run would go here. We don't have a permitted Indian live feed, so we
won't fake one."*

---

## 60-second version

1. (15 s) *"Replay of a held-out day, NTES data via pjay-in, not live."* 12712 at 20:34: BZA
   schedule 21:35 / carry-forward 22:09 / model 21:40 [21:30–21:55], AGING.
2. (15 s) Play to 20:45: NDO report → FRESH, 21:39 [21:30–21:51]. Jump to 21:55: arrived 21:33,
   inside the window; carry-forward was 37 min off.
3. (10 s) 12704 at 21:35: DARK, ETA withdrawn, carry-forward only.
4. (20 s) Scoreboard: MAE 8.8 vs 14.0 on 1.89M held-out forecasts; coverage 79–80% at every
   freshness. One miss: 20708 at EE, 34 min outside its window and worse than carry-forward.

## Fallback plan

| Problem | Do this |
|---|---|
| Lake API won't start / is slow | `uv run python -m tle.api --engine fake`. It gives synthetic data on the same corridor. **Say "synthetic data"**; none of the numbers in this sheet apply. |
| No API at all | `cd web && npm run dev:mock` → **http://localhost:5173/?mock**. The UI also switches to mock by itself if `/api/v1/healthz` doesn't answer within 2.5 s. A **"Mock data"** flag shows in the top bar. Say so. |
| Web build missing at `/` | `cd web && npm run build`, or use `npm run dev` (:5173, proxies to :8000). |
| Model performance page fails | Open `reports/scoreboard_v2.md` and `reports/lag_stress_v2.md` directly. |
| Chat asked for | Without `ANTHROPIC_API_KEY` it answers 503 by design ("Chat is off"). Don't promise it. |
| Wrong numbers on screen | Trust the screen, not this sheet. Rerun `demo_check.py` afterwards. |

## Q&A prep

| Likely question | Truthful answer | Pointer |
|---|---|---|
| Is this live? | No. It is a replay of a held-out day through point-in-time rules. pjay-in publishes the day after. A live feed needs a licensed provider. | `docs/data-sources.md` §D |
| How do you know there's no leakage? | Features use only reports with `occurred_at + 2 min ≤ issue time`. Priors come from training days only. Train, calibration and test are chronological with gap days. Serving uses the same feature code as training (parity test). Actuals aren't loaded at serve time. | `tle/features/contract.py`, C15 handoff |
| What is the label? | Station-reported arrivals only. NTES-filled estimates are excluded. This is a placeholder policy the owner decides. | `tle/ingest/labels.py` |
| Why is carry-forward the baseline? | It's what a delay display implies ("running 35 min late"). We also beat historical recovery (12.1) and schedule (45.1). | scoreboard_v2 |
| Is 2 min the real reporting lag? | Assumed. The data has no per-report availability time. The stress test shows what happens up to 30 min. | `reports/lag_stress_v2.md` |
| Only 10 test days? | Yes, and Oct–Nov only: no fog season, no monsoon. The CIs resample whole days, but 10 days is still small. | README limitations |
| Does the network/graph help? | Not for accuracy: −0.13% (ablation). We kept it for the hold what-if and explanations, and we say so. | `reports/ablation_v3.md` |
| Why not the neural model? | It's 0.8% better, but slower and less explainable. It runs in shadow; promotion needs a fixed prospective window. | `reports/seqnet_v1.md` |
| What about cancellations / diversions? | Excluded from training and scoring (~5.6% of runs incl. "incomplete"). At serve time cancelled/diverted show EXCEPTION with no ETA. | C15 handoff |
| How good was it on the demo day itself? | Rehearsal count, not a scoreboard metric: of 2,760 windowed forecasts on BZA-corridor stops that day (stop-history endpoint, overdue ones excluded), 2,254 (81.7%) contained the actual. The worst raw "miss" is 67256 at BZA, with an actual about 14 h after the window. That looks like a data problem; we have not investigated it. | this sheet |
| Is the connection % a probability? | Only paired history (n ≥ 10 past days) gets a %. Otherwise the UI says "Margins only — not a probability". There are no labelled transfers, so no Brier score. | C19 handoff |
| Chat / Telegram? | Built and tested with fakes. They need the owner's API key / bot token, and were never run live. | C20, C21 handoffs |
| Privacy for crowd reports? | Reporter is HMAC-hashed, station-granular location, never used as a label, in-memory. | C22 handoff |

## What NOT to claim

- Not "live", not "real-time Indian feed", not "official NTES".
- Not "predicts delays caused by train X". Contributions are not causes, and the hold scenario is
  hypothetical.
- Not "the graph/GNN improves accuracy". It didn't (−0.13%). Don't call the seqnet "deployed".
- Not "works in fog season / all of India year-round". Two months of data and 10 test days.
- Not "the window balloons when data goes stale" for a single train. It holds its width, then
  the ETA is withdrawn. The coverage claim is the test-set stress test.
- Not "X% chance you make your connection" unless the UI shows paired history, and even then
  it's a historical frequency on 25 days.
- Not that chat, Telegram or the cab/food handoff were used for real. The handoff is simulated
  (no order or ride is created).
- Don't quote numbers that `demo_check.py` did not just PASS.
