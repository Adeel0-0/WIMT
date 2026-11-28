# Rail ETA evaluation

- **generated_at**: 2026-11-27T16:17:57+00:00
- **split**: train: 2026-10-08, 2026-11-04; calib: 2026-11-06, 2026-11-12; test: 2026-11-14, 2026-11-23
- **archive_dates**: 2025-02-08, 2026-02-07
- **live_run_frac**: 0.2
- **archive_run_frac**: 0.2
- **max_live_train**: 3000000
- **max_arch_train**: 3000000
- **archive_eligible_rows_built**: 20707568
- **features**: FEATURES_V2 (own-train)
- **n_estimators**: 600
- **fits**: A_live: train_rows: 3000000; fit_s: 217; B1_live+arch_w1: train_rows: 6000000; fit_s: 459; arch_weight: 1.0; B05_live+arch_w0.5: train_rows: 6000000; fit_s: 5539; arch_weight: 0.5; C_live_disrupted: train_rows: 3000000; fit_s: 205
- **build_stats**: A: runs_total: 374011; runs_exception_excluded: 21313; runs_sampled: 70207; issue_events: 1688041; issue_events_dropped_no_sched_or_delay: 202; leak_dropped: 1378; rows: 11136393; C: runs_total: 374011; runs_exception_excluded: 9435; runs_sampled: 72610; runs_disrupted_kept: 2403; issue_events: 1750016; issue_events_dropped_no_sched_or_delay: 202; targets_dropped_after_cut: 38382; leak_dropped: 1733; rows: 11518205; arch: runs_total: 1093348; runs_exception_excluded: 0; runs_sampled: 218769; issue_events: 3252210; issue_events_dropped_no_sched_or_delay: 0; leak_dropped: 4210; rows: 20816405
- **seconds**: 7151

**How to read this.** Every forecast predicts the *residual* r = (actual arrival delay at the target) - (delay at the last reported event, d_last); the ETA is scheduled arrival + d_last + predicted r. *Carry-forward* is the baseline that predicts r = 0 (the train keeps its current delay). Errors are in minutes, error = q50 - r, positive = predicted too late. MAE / median / p90 are of |error|; bias is mean error; within5 is the share of forecasts within 5 minutes. *Coverage* is the share of actual residuals inside the [q10, q90] interval (nominal 80%); width is q90 - q10. Pinball is the mean quantile loss over q10/q50/q90 and the interval score is the Gneiting-Raftery score of the 80% interval (lower is better for both). In paired comparisons delta = MAE(model) - MAE(base): negative means the model is better; the 95% CI comes from resampling whole service days. All models are scored on the same rows (common support).

## Overall (live test, common support)

| model | group | n | n_runs | mae | median_ae | p90_ae | bias | within5 | coverage | width_median | pinball | interval_score |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| carry_forward | all | 1894378 | 15595 | 14.0 | 8.0 | 34.0 | -5.3 | 41.1% | 5.4% | 0.0 | 7.0 | 139.6 |
| A_live | all | 1894378 | 15595 | 8.8 | 4.4 | 21.1 | -1.8 | 53.4% | 79.7% | 22.3 | 2.9 | 43.9 |
| B1_live+arch_w1 | all | 1894378 | 15595 | 9.3 | 4.7 | 22.2 | -2.3 | 51.6% | 79.5% | 23.7 | 3.1 | 46.0 |
| B05_live+arch_w0.5 | all | 1894378 | 15595 | 9.2 | 4.7 | 22.1 | -2.2 | 51.7% | 79.6% | 23.7 | 3.1 | 45.8 |
| C_live_disrupted | all | 1894378 | 15595 | 9.0 | 4.7 | 21.3 | -1.5 | 51.9% | 79.9% | 23.6 | 3.0 | 44.9 |

## By horizon

| model | horizon_bucket | n | n_runs | mae | median_ae | p90_ae | bias | within5 | coverage | width_median | pinball | interval_score |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| carry_forward | 0-15 | 489893 | 14830 | 6.1 | 3.0 | 15.0 | -3.4 | 68.3% | 11.2% | 0.0 | 3.1 | 61.0 |
| carry_forward | 15-30 | 250455 | 14240 | 9.0 | 5.0 | 21.0 | -4.5 | 51.9% | 6.2% | 0.0 | 4.5 | 90.2 |
| carry_forward | 30-60 | 399691 | 14204 | 13.4 | 8.0 | 31.0 | -5.9 | 36.2% | 3.8% | 0.0 | 6.7 | 134.5 |
| carry_forward | 60-90 | 291165 | 10900 | 18.6 | 13.0 | 42.0 | -7.2 | 25.3% | 2.5% | 0.0 | 9.3 | 186.0 |
| carry_forward | 90-180 | 463174 | 9247 | 22.5 | 15.0 | 50.0 | -5.9 | 20.7% | 1.9% | 0.0 | 11.2 | 224.6 |
| A_live | 0-15 | 489893 | 14830 | 4.2 | 2.0 | 9.8 | -1.1 | 77.4% | 79.3% | 8.8 | 1.4 | 21.7 |
| A_live | 15-30 | 250455 | 14240 | 5.9 | 3.1 | 13.7 | -1.4 | 65.6% | 79.4% | 13.8 | 2.0 | 30.2 |
| A_live | 30-60 | 399691 | 14204 | 8.5 | 4.8 | 19.5 | -1.7 | 51.2% | 80.0% | 21.5 | 2.8 | 42.1 |
| A_live | 60-90 | 291165 | 10900 | 11.4 | 7.0 | 25.8 | -2.2 | 38.9% | 80.2% | 29.4 | 3.8 | 56.1 |
| A_live | 90-180 | 463174 | 9247 | 14.0 | 8.7 | 31.5 | -2.8 | 32.3% | 79.8% | 35.6 | 4.6 | 68.7 |
| B1_live+arch_w1 | 0-15 | 489893 | 14830 | 4.3 | 2.0 | 10.2 | -1.3 | 76.4% | 79.2% | 9.3 | 1.5 | 22.7 |
| B1_live+arch_w1 | 15-30 | 250455 | 14240 | 6.2 | 3.3 | 14.3 | -1.7 | 64.0% | 79.5% | 14.6 | 2.1 | 31.5 |
| B1_live+arch_w1 | 30-60 | 399691 | 14204 | 8.9 | 5.1 | 20.5 | -2.2 | 49.1% | 80.0% | 23.0 | 3.0 | 44.0 |
| B1_live+arch_w1 | 60-90 | 291165 | 10900 | 12.1 | 7.5 | 27.1 | -2.8 | 36.7% | 79.8% | 31.4 | 4.0 | 59.0 |
| B1_live+arch_w1 | 90-180 | 463174 | 9247 | 14.8 | 9.3 | 33.1 | -3.4 | 30.2% | 79.3% | 37.8 | 4.9 | 72.2 |
| B05_live+arch_w0.5 | 0-15 | 489893 | 14830 | 4.3 | 2.0 | 10.1 | -1.2 | 76.5% | 79.3% | 9.3 | 1.5 | 22.5 |
| B05_live+arch_w0.5 | 15-30 | 250455 | 14240 | 6.1 | 3.2 | 14.2 | -1.7 | 64.2% | 79.5% | 14.7 | 2.1 | 31.3 |
| B05_live+arch_w0.5 | 30-60 | 399691 | 14204 | 8.9 | 5.1 | 20.3 | -2.1 | 49.2% | 80.0% | 23.0 | 2.9 | 43.8 |
| B05_live+arch_w0.5 | 60-90 | 291165 | 10900 | 12.0 | 7.5 | 26.9 | -2.7 | 36.8% | 79.9% | 31.4 | 4.0 | 58.7 |
| B05_live+arch_w0.5 | 90-180 | 463174 | 9247 | 14.7 | 9.3 | 32.9 | -3.4 | 30.4% | 79.4% | 37.7 | 4.8 | 71.8 |
| C_live_disrupted | 0-15 | 489893 | 14830 | 4.3 | 2.1 | 10.2 | -0.8 | 76.1% | 79.9% | 10.4 | 1.5 | 22.8 |
| C_live_disrupted | 15-30 | 250455 | 14240 | 6.1 | 3.3 | 14.0 | -1.0 | 63.4% | 79.8% | 16.1 | 2.1 | 31.5 |
| C_live_disrupted | 30-60 | 399691 | 14204 | 8.8 | 5.2 | 19.9 | -1.1 | 48.4% | 80.1% | 23.7 | 2.9 | 43.9 |
| C_live_disrupted | 60-90 | 291165 | 10900 | 11.5 | 7.1 | 25.9 | -1.8 | 38.1% | 80.3% | 30.5 | 3.8 | 56.5 |
| C_live_disrupted | 90-180 | 463174 | 9247 | 14.0 | 8.8 | 31.5 | -2.6 | 31.8% | 79.7% | 36.4 | 4.6 | 69.0 |

## By freshness

| model | freshness | n | n_runs | mae | median_ae | p90_ae | bias | within5 | coverage | width_median | pinball | interval_score |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| carry_forward | AGING | 474139 | 14143 | 14.0 | 8.0 | 34.0 | -5.3 | 41.0% | 5.4% | 0.0 | 7.0 | 139.5 |
| carry_forward | FRESH | 1183072 | 15227 | 13.9 | 8.0 | 34.0 | -5.3 | 41.1% | 5.4% | 0.0 | 7.0 | 139.5 |
| carry_forward | STALE | 237167 | 12498 | 14.0 | 8.0 | 34.0 | -5.3 | 41.1% | 5.4% | 0.0 | 7.0 | 140.3 |
| A_live | AGING | 474139 | 14143 | 8.8 | 4.5 | 21.1 | -1.8 | 53.4% | 79.8% | 22.3 | 2.9 | 43.8 |
| A_live | FRESH | 1183072 | 15227 | 8.8 | 4.4 | 21.1 | -1.8 | 53.4% | 79.7% | 22.3 | 2.9 | 43.8 |
| A_live | STALE | 237167 | 12498 | 8.9 | 4.5 | 21.3 | -1.9 | 53.2% | 79.8% | 22.4 | 3.0 | 44.7 |
| B1_live+arch_w1 | AGING | 474139 | 14143 | 9.3 | 4.7 | 22.1 | -2.3 | 51.5% | 79.7% | 23.7 | 3.1 | 45.9 |
| B1_live+arch_w1 | FRESH | 1183072 | 15227 | 9.3 | 4.7 | 22.2 | -2.3 | 51.7% | 79.5% | 23.7 | 3.1 | 45.9 |
| B1_live+arch_w1 | STALE | 237167 | 12498 | 9.4 | 4.8 | 22.3 | -2.3 | 51.4% | 79.5% | 23.8 | 3.1 | 46.7 |
| B05_live+arch_w0.5 | AGING | 474139 | 14143 | 9.2 | 4.7 | 21.9 | -2.3 | 51.7% | 79.7% | 23.7 | 3.1 | 45.7 |
| B05_live+arch_w0.5 | FRESH | 1183072 | 15227 | 9.2 | 4.7 | 22.1 | -2.2 | 51.8% | 79.6% | 23.7 | 3.1 | 45.7 |
| B05_live+arch_w0.5 | STALE | 237167 | 12498 | 9.3 | 4.7 | 22.2 | -2.3 | 51.5% | 79.7% | 23.8 | 3.1 | 46.5 |
| C_live_disrupted | AGING | 474139 | 14143 | 9.0 | 4.7 | 21.3 | -1.5 | 51.9% | 80.1% | 23.6 | 3.0 | 44.8 |
| C_live_disrupted | FRESH | 1183072 | 15227 | 9.0 | 4.7 | 21.3 | -1.5 | 51.9% | 79.8% | 23.6 | 3.0 | 44.8 |
| C_live_disrupted | STALE | 237167 | 12498 | 9.1 | 4.7 | 21.5 | -1.6 | 51.8% | 80.1% | 23.4 | 3.0 | 45.7 |

## Paired vs A_live (bootstrap by day)

| base | model | group | n | n_days | mae_base | mae_model | delta | pct | ci_lo | ci_hi |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| A_live | B1_live+arch_w1 | all | 1894378 | 10 | 8.8 | 9.3 | 0.5 | +5.3% | 0.4 | 0.5 |
| A_live | B05_live+arch_w0.5 | all | 1894378 | 10 | 8.8 | 9.2 | 0.4 | +4.8% | 0.4 | 0.5 |
| A_live | C_live_disrupted | all | 1894378 | 10 | 8.8 | 9.0 | 0.2 | +2.0% | 0.1 | 0.2 |

## Paired vs A_live by freshness

| base | model | freshness | n | n_days | mae_base | mae_model | delta | pct | ci_lo | ci_hi |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| A_live | B1_live+arch_w1 | AGING | 474139 | 10 | 8.8 | 9.3 | 0.5 | +5.2% | 0.4 | 0.5 |
| A_live | B1_live+arch_w1 | FRESH | 1183072 | 10 | 8.8 | 9.3 | 0.5 | +5.4% | 0.4 | 0.5 |
| A_live | B1_live+arch_w1 | STALE | 237167 | 10 | 8.9 | 9.4 | 0.5 | +5.1% | 0.4 | 0.5 |
| A_live | B05_live+arch_w0.5 | AGING | 474139 | 10 | 8.8 | 9.2 | 0.4 | +4.6% | 0.3 | 0.5 |
| A_live | B05_live+arch_w0.5 | FRESH | 1183072 | 10 | 8.8 | 9.2 | 0.4 | +4.9% | 0.4 | 0.5 |
| A_live | B05_live+arch_w0.5 | STALE | 237167 | 10 | 8.9 | 9.3 | 0.4 | +4.6% | 0.3 | 0.5 |
| A_live | C_live_disrupted | AGING | 474139 | 10 | 8.8 | 9.0 | 0.2 | +2.0% | 0.1 | 0.2 |
| A_live | C_live_disrupted | FRESH | 1183072 | 10 | 8.8 | 9.0 | 0.2 | +2.0% | 0.2 | 0.2 |
| A_live | C_live_disrupted | STALE | 237167 | 10 | 8.9 | 9.1 | 0.2 | +1.9% | 0.1 | 0.2 |

## Paired vs carry_forward

| base | model | group | n | n_days | mae_base | mae_model | delta | pct | ci_lo | ci_hi |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| carry_forward | A_live | all | 1894378 | 10 | 14.0 | 8.8 | -5.2 | -36.9% | -5.3 | -4.9 |
| carry_forward | B1_live+arch_w1 | all | 1894378 | 10 | 14.0 | 9.3 | -4.7 | -33.5% | -4.8 | -4.5 |
| carry_forward | B05_live+arch_w0.5 | all | 1894378 | 10 | 14.0 | 9.2 | -4.7 | -33.9% | -4.9 | -4.6 |
| carry_forward | C_live_disrupted | all | 1894378 | 10 | 14.0 | 9.0 | -5.0 | -35.7% | -5.1 | -4.8 |

## Coverage by freshness (nominal 80%)

| model | freshness | n | nominal | empirical | width_median |
|---|---|---:|---:|---:|---:|
| A_live | AGING | 474139 | 80.0% | 79.8% | 22.3 |
| A_live | FRESH | 1183072 | 80.0% | 79.7% | 22.3 |
| A_live | STALE | 237167 | 80.0% | 79.8% | 22.4 |
| B1_live+arch_w1 | AGING | 474139 | 80.0% | 79.7% | 23.7 |
| B1_live+arch_w1 | FRESH | 1183072 | 80.0% | 79.5% | 23.7 |
| B1_live+arch_w1 | STALE | 237167 | 80.0% | 79.5% | 23.8 |
| B05_live+arch_w0.5 | AGING | 474139 | 80.0% | 79.7% | 23.7 |
| B05_live+arch_w0.5 | FRESH | 1183072 | 80.0% | 79.6% | 23.7 |
| B05_live+arch_w0.5 | STALE | 237167 | 80.0% | 79.7% | 23.8 |
| C_live_disrupted | AGING | 474139 | 80.0% | 80.1% | 23.6 |
| C_live_disrupted | FRESH | 1183072 | 80.0% | 79.8% | 23.6 |
| C_live_disrupted | STALE | 237167 | 80.0% | 80.1% | 23.4 |

## Coverage by freshness x horizon

| model | freshness | horizon_bucket | n | nominal | empirical | width_median |
|---|---|---|---:|---:|---:|---:|
| A_live | AGING | 0-15 | 188600 | 80.0% | 79.5% | 10.1 |
| A_live | AGING | 15-30 | 53182 | 80.0% | 79.8% | 20.3 |
| A_live | AGING | 30-60 | 82952 | 80.0% | 80.1% | 26.7 |
| A_live | AGING | 60-90 | 63993 | 80.0% | 80.3% | 32.4 |
| A_live | AGING | 90-180 | 85412 | 80.0% | 79.7% | 36.9 |
| A_live | FRESH | 0-15 | 168887 | 80.0% | 79.0% | 5.8 |
| A_live | FRESH | 15-30 | 176760 | 80.0% | 79.2% | 11.1 |
| A_live | FRESH | 30-60 | 282208 | 80.0% | 79.9% | 18.7 |
| A_live | FRESH | 60-90 | 201204 | 80.0% | 80.1% | 27.7 |
| A_live | FRESH | 90-180 | 354013 | 80.0% | 79.8% | 35.1 |
| A_live | STALE | 0-15 | 132406 | 80.0% | 79.5% | 13.1 |
| A_live | STALE | 15-30 | 20513 | 80.0% | 79.4% | 26.9 |
| A_live | STALE | 30-60 | 34531 | 80.0% | 80.5% | 31.9 |
| A_live | STALE | 60-90 | 25968 | 80.0% | 80.3% | 35.7 |
| A_live | STALE | 90-180 | 23749 | 80.0% | 80.3% | 38.6 |
| B1_live+arch_w1 | AGING | 0-15 | 188600 | 80.0% | 79.4% | 10.8 |
| B1_live+arch_w1 | AGING | 15-30 | 53182 | 80.0% | 79.9% | 21.9 |
| B1_live+arch_w1 | AGING | 30-60 | 82952 | 80.0% | 80.2% | 28.6 |
| B1_live+arch_w1 | AGING | 60-90 | 63993 | 80.0% | 79.9% | 34.5 |
| B1_live+arch_w1 | AGING | 90-180 | 85412 | 80.0% | 79.6% | 39.3 |
| B1_live+arch_w1 | FRESH | 0-15 | 168887 | 80.0% | 79.1% | 6.1 |
| B1_live+arch_w1 | FRESH | 15-30 | 176760 | 80.0% | 79.4% | 11.9 |
| B1_live+arch_w1 | FRESH | 30-60 | 282208 | 80.0% | 79.9% | 20.2 |
| B1_live+arch_w1 | FRESH | 60-90 | 201204 | 80.0% | 79.8% | 29.6 |
| B1_live+arch_w1 | FRESH | 90-180 | 354013 | 80.0% | 79.2% | 37.2 |
| B1_live+arch_w1 | STALE | 0-15 | 132406 | 80.0% | 79.3% | 14.1 |
| B1_live+arch_w1 | STALE | 15-30 | 20513 | 80.0% | 79.7% | 29.2 |
| B1_live+arch_w1 | STALE | 30-60 | 34531 | 80.0% | 79.9% | 33.9 |
| B1_live+arch_w1 | STALE | 60-90 | 25968 | 80.0% | 80.0% | 37.9 |
| B1_live+arch_w1 | STALE | 90-180 | 23749 | 80.0% | 79.6% | 40.4 |
| B05_live+arch_w0.5 | AGING | 0-15 | 188600 | 80.0% | 79.4% | 10.8 |
| B05_live+arch_w0.5 | AGING | 15-30 | 53182 | 80.0% | 79.8% | 21.8 |
| B05_live+arch_w0.5 | AGING | 30-60 | 82952 | 80.0% | 80.2% | 28.6 |
| B05_live+arch_w0.5 | AGING | 60-90 | 63993 | 80.0% | 79.9% | 34.5 |
| B05_live+arch_w0.5 | AGING | 90-180 | 85412 | 80.0% | 79.7% | 39.2 |
| B05_live+arch_w0.5 | FRESH | 0-15 | 168887 | 80.0% | 79.0% | 6.1 |
| B05_live+arch_w0.5 | FRESH | 15-30 | 176760 | 80.0% | 79.4% | 12.0 |
| B05_live+arch_w0.5 | FRESH | 30-60 | 282208 | 80.0% | 79.9% | 20.2 |
| B05_live+arch_w0.5 | FRESH | 60-90 | 201204 | 80.0% | 79.9% | 29.7 |
| B05_live+arch_w0.5 | FRESH | 90-180 | 354013 | 80.0% | 79.3% | 37.1 |
| B05_live+arch_w0.5 | STALE | 0-15 | 132406 | 80.0% | 79.5% | 14.1 |
| B05_live+arch_w0.5 | STALE | 15-30 | 20513 | 80.0% | 79.7% | 29.2 |
| B05_live+arch_w0.5 | STALE | 30-60 | 34531 | 80.0% | 80.1% | 34.0 |
| B05_live+arch_w0.5 | STALE | 60-90 | 25968 | 80.0% | 80.0% | 37.9 |
| B05_live+arch_w0.5 | STALE | 90-180 | 23749 | 80.0% | 79.8% | 40.3 |
| C_live_disrupted | AGING | 0-15 | 188600 | 80.0% | 80.1% | 12.0 |
| C_live_disrupted | AGING | 15-30 | 53182 | 80.0% | 80.0% | 23.0 |
| C_live_disrupted | AGING | 30-60 | 82952 | 80.0% | 80.3% | 28.1 |
| C_live_disrupted | AGING | 60-90 | 63993 | 80.0% | 80.5% | 33.5 |
| C_live_disrupted | AGING | 90-180 | 85412 | 80.0% | 79.8% | 37.8 |
| C_live_disrupted | FRESH | 0-15 | 168887 | 80.0% | 79.4% | 6.7 |
| C_live_disrupted | FRESH | 15-30 | 176760 | 80.0% | 79.8% | 13.2 |
| C_live_disrupted | FRESH | 30-60 | 282208 | 80.0% | 80.0% | 21.6 |
| C_live_disrupted | FRESH | 60-90 | 201204 | 80.0% | 80.3% | 28.8 |
| C_live_disrupted | FRESH | 90-180 | 354013 | 80.0% | 79.7% | 35.9 |
| C_live_disrupted | STALE | 0-15 | 132406 | 80.0% | 80.0% | 15.2 |
| C_live_disrupted | STALE | 15-30 | 20513 | 80.0% | 79.2% | 27.9 |
| C_live_disrupted | STALE | 30-60 | 34531 | 80.0% | 80.5% | 32.9 |
| C_live_disrupted | STALE | 60-90 | 25968 | 80.0% | 80.3% | 36.3 |
| C_live_disrupted | STALE | 90-180 | 23749 | 80.0% | 80.2% | 39.2 |

## Disrupted-run test rows (incomplete/partially_cancelled/diverted, pre-cut)

| model | group | n | n_runs | mae | median_ae | p90_ae | bias | within5 | coverage | width_median | pinball | interval_score |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| carry_forward | all | 55405 | 428 | 15.8 | 8.0 | 38.0 | -8.2 | 38.6% | 4.8% | 0.0 | 7.9 | 157.8 |
| A_live | all | 55405 | 428 | 13.8 | 6.8 | 34.2 | -7.5 | 41.3% | 62.3% | 20.0 | 5.1 | 84.1 |
| C_live_disrupted | all | 55405 | 428 | 11.8 | 6.3 | 27.9 | -3.3 | 43.5% | 79.2% | 30.5 | 4.0 | 61.2 |

## Disrupted rows: C vs A (paired)

| base | model | group | n | n_days | mae_base | mae_model | delta | pct | ci_lo | ci_hi |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| A_live | C_live_disrupted | all | 55405 | 10 | 13.8 | 11.8 | -1.9 | -14.0% | -2.5 | -1.3 |
