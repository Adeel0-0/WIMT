# Archive and disrupted-run ablation (card C29)

Full tables: `reports/archive_ablation_tables.md` (+ `.json`, `.log`). Script: `jobs/archive_ablation.py`.

## Setup

* Lake after `jobs/relabel.py` (spike rule + default label policy) for pjay_live and pjay_2025.
* v2 settings for every variant: lag 2 min, `age_max_min=60`, `fresh_share=0.5`, own-train
  features `FEATURES_V2`, LightGBM `DEFAULT_PARAMS` (600 rounds, early stopping on 500k live
  calib rows), conformal strata horizon_bucket x freshness, calibrated on LIVE calib days.
* Split (as v2): train 2026-10-08..11-04, calib 11-06..11-12, **test 11-14..11-23**.
* Test = the same 1,894,378 label-eligible live forecasts (15,595 completed runs, station-reported
  labels) for every model. Paired deltas use a day bootstrap (10 days).

| variant | train rows | what changes |
|---|---:|---|
| A live only | 3.0M (of 20% live runs) | = v2 recipe on the relabelled lake |
| B1 live + archive, w 1.0 | 3.0M live + 3.0M archive | pjay_2025 2025-02-08..2026-02-07, 20% of 1.09M runs (20.7M eligible rows built, 3M sampled), `archive_evidence=True`, hist priors on live train + all archive dates |
| B05 live + archive, w 0.5 | same | archive rows weight 0.5 |
| C live, `disrupted=True` | 3.0M | 2,403 sampled disrupted runs kept up to their cut; 38,382 post-cut targets dropped |

## Results (live test)

| model | MAE | vs carry-forward | vs A (95% CI) | bias | 80% coverage | median width |
|---|---:|---:|---:|---:|---:|---:|
| carry_forward | 14.0 | | | -5.3 | 5.4% | 0 |
| **A live only** | **8.81** | -36.9% | | -1.8 | 79.7% | 22.3 |
| B1 + archive w1 | 9.27 | -33.5% | +5.3% (+0.4..+0.5 min) | -2.3 | 79.5% | 23.7 |
| B05 + archive w0.5 | 9.23 | -33.9% | +4.8% (+0.4..+0.5 min) | -2.2 | 79.6% | 23.7 |
| C disrupted | 8.99 | -35.7% | +2.0% (+0.1..+0.2 min) | -1.5 | 79.9% | 23.6 |

* The archive makes every horizon and every freshness tier worse (+4.6..+5.4%, CIs all > 0);
  halving its weight barely helps. Coverage stays ~80% (conformal on live calib absorbs it) but
  windows get ~6% wider.
* C is 2% worse on completed runs, but on the **disrupted-run test rows** (55,405 forecasts,
  428 incomplete / partially cancelled / diverted runs, targets before the cut) it is much better:

| disrupted test rows | MAE | bias | coverage | width |
|---|---:|---:|---:|---:|
| carry_forward | 15.8 | -8.2 | 4.8% | 0 |
| A live only | 13.8 | -7.5 | **62.3%** | 20.0 |
| C disrupted | 11.8 (-14.0%, CI -2.5..-1.3 min) | -3.3 | 79.2% | 30.5 |

  Disrupted rows are 2.8% of all live test forecasts, so pooled over both sets A is still
  better (about 8.95 vs 9.07 MAE), but A under-covers disrupted runs badly (62% vs 80% nominal).

## Why the archive does not help (likely)

pjay_2025 is a different kind of evidence: one reconstructed delay per stop (origin departure,
then arrivals only, no dwell), a single timetable for the year, completed runs only, and no
reported flags. Its `d_trend`, `n_reported_so_far` and `dwell_over_min` mean different things
than in the live feed, and its priors come from the 2025 timetable. More rows of a shifted
distribution pull the quantiles away from the live residuals. Its year of winter-fog data may
still matter for a winter test period, which these 10 November test days cannot show.

## Recommendation for the champion retrain (C33)

Keep the **v2 live-only recipe** on the relabelled lake:

```python
build_all(lake, "pjay_live", version=<new>, sample_runs_frac=0.2, seed=0,
          age_max_min=C.AGE_MAX_MIN,      # 60
          disrupted=False, archive_evidence=False, context=False)
# jobs/train.py --feature-set own --strata horizon_bucket freshness  (as lgbm_q_v2)
```

i.e. builder flags `disrupted=False, archive_evidence=False` (the defaults). Use the explicit v2
split (train 10-08..11-04, calib 11-06..11-12, test 11-14..11-23) or `default_split` on the
current date range. Do **not** add pjay_2025 at weight 1.0 or 0.5.

Open follow-ups, not adopted: (1) `disrupted=True` as a separate model or calibration stratum
used only once a run is known to be disrupted (it fixes coverage there: 62% to 79%); (2) archive
only for the hist priors or for winter test days; (3) a winter prospective check of A.

## Notes on this run

* Compute exceeded the 60-minute budget: the B05 fit took 92 min wall time because two copies
  of the job ran at once (an orphaned first copy that was believed dead) and both used all cores.
  These results come from that first copy. It ran to completion with the settings above
  (3M + 3M rows) and wrote `archive_ablation_tables.md/json/log` at 21:47 IST. The script now
  caches each model's test predictions under `data/lake/features/_c29_preds/` and has a
  `--threads` option, so an interrupted rerun can resume.
* Features written (gitignored): `data/lake/features/v=c29_live` (11.14M rows),
  `v=c29_live_disr` (11.52M), `v=c29_arch` (20.8M).
