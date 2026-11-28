# Rail ETA evaluation

- **Data source**: pjay-in/indian-railways-delays (NTES, CC BY 4.0), source=pjay_live
- **generated_at**: 2026-11-26T18:54:27+00:00
- **features_version**: 1
- **split_dates**: train: 2026-10-08, 2026-11-04; calib: 2026-11-06, 2026-11-12; test: 2026-11-14, 2026-11-23
- **rows**: train: 6000000; calib: 1768537; test: 2496862
- **lag_assumption_min**: 2.0
- **evidence**: station-reported observations only
- **models**: lgbm_q: lgbm_q_v1

**How to read this.** Every forecast predicts the *residual* r = (actual arrival delay at the target) - (delay at the last reported event, d_last); the ETA is scheduled arrival + d_last + predicted r. *Carry-forward* is the baseline that predicts r = 0 (the train keeps its current delay). Errors are in minutes, error = q50 - r, positive = predicted too late. MAE / median / p90 are of |error|; bias is mean error; within5 is the share of forecasts within 5 minutes. *Coverage* is the share of actual residuals inside the [q10, q90] interval (nominal 80%); width is q90 - q10. Pinball is the mean quantile loss over q10/q50/q90 and the interval score is the Gneiting-Raftery score of the 80% interval (lower is better for both). In paired comparisons delta = MAE(model) - MAE(base): negative means the model is better; the 95% CI comes from resampling whole service days. All models are scored on the same rows (common support).

## Overall (test)

| model | group | n | n_runs | mae | median_ae | p90_ae | bias | within5 | coverage | width_median | pinball | interval_score |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| schedule | all | 1893489 | 15592 | 45.1 | 22.0 | 112.0 | -43.9 | 16.6% | 2.0% | 0.0 | 22.6 | 451.4 |
| carry_forward | all | 1893489 | 15592 | 14.0 | 8.0 | 34.0 | -5.3 | 41.1% | 5.4% | 0.0 | 7.0 | 139.9 |
| hist_recovery | all | 1893489 | 15592 | 12.0 | 6.0 | 29.0 | -2.2 | 45.6% | 79.2% | 32.0 | 4.0 | 59.9 |
| lgbm_q | all | 1893489 | 15592 | 8.8 | 4.4 | 21.1 | -1.9 | 53.4% | 79.7% | 22.5 | 2.9 | 44.1 |

## By horizon (test)

| model | horizon_bucket | n | n_runs | mae | median_ae | p90_ae | bias | within5 | coverage | width_median | pinball | interval_score |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| schedule | 0-15 | 246800 | 13493 | 33.2 | 16.0 | 80.0 | -33.1 | 20.0% | 2.2% | 0.0 | 16.6 | 332.1 |
| schedule | 15-30 | 285164 | 14187 | 37.3 | 18.0 | 91.0 | -36.9 | 19.3% | 2.3% | 0.0 | 18.6 | 372.8 |
| schedule | 30-60 | 458263 | 14451 | 42.6 | 21.0 | 105.0 | -41.7 | 17.7% | 2.3% | 0.0 | 21.3 | 425.8 |
| schedule | 60-90 | 324647 | 11164 | 50.5 | 26.0 | 125.0 | -49.0 | 14.3% | 1.8% | 0.0 | 25.3 | 505.3 |
| schedule | 90-180 | 578615 | 9456 | 53.1 | 26.0 | 132.0 | -50.9 | 14.2% | 1.7% | 0.0 | 26.6 | 531.2 |
| carry_forward | 0-15 | 246800 | 13493 | 3.3 | 2.0 | 7.0 | -2.4 | 85.0% | 16.3% | 0.0 | 1.7 | 33.2 |
| carry_forward | 15-30 | 285164 | 14187 | 6.7 | 4.0 | 15.0 | -3.7 | 60.5% | 7.5% | 0.0 | 3.4 | 67.5 |
| carry_forward | 30-60 | 458263 | 14451 | 11.4 | 7.0 | 26.0 | -5.3 | 41.0% | 4.3% | 0.0 | 5.7 | 113.9 |
| carry_forward | 60-90 | 324647 | 11164 | 17.4 | 12.0 | 39.0 | -7.2 | 26.7% | 2.6% | 0.0 | 8.7 | 174.2 |
| carry_forward | 90-180 | 578615 | 9456 | 22.2 | 15.0 | 50.0 | -6.2 | 21.0% | 2.0% | 0.0 | 11.1 | 222.3 |
| hist_recovery | 0-15 | 246800 | 13493 | 2.8 | 1.5 | 6.0 | -1.0 | 88.8% | 82.7% | 7.0 | 1.0 | 15.8 |
| hist_recovery | 15-30 | 285164 | 14187 | 5.6 | 3.0 | 13.0 | -1.5 | 68.4% | 79.7% | 15.0 | 1.9 | 30.0 |
| hist_recovery | 30-60 | 458263 | 14451 | 9.6 | 6.0 | 22.0 | -1.9 | 47.0% | 79.1% | 27.0 | 3.2 | 48.4 |
| hist_recovery | 60-90 | 324647 | 11164 | 14.6 | 10.0 | 32.0 | -2.4 | 31.0% | 78.2% | 41.6 | 4.8 | 71.7 |
| hist_recovery | 90-180 | 578615 | 9456 | 19.5 | 13.0 | 43.0 | -3.1 | 23.1% | 78.0% | 54.3 | 6.4 | 95.8 |
| lgbm_q | 0-15 | 246800 | 13493 | 2.5 | 1.3 | 5.2 | -0.7 | 89.4% | 79.1% | 5.5 | 0.9 | 13.6 |
| lgbm_q | 15-30 | 285164 | 14187 | 4.6 | 2.5 | 10.3 | -1.2 | 73.3% | 79.3% | 10.7 | 1.6 | 24.2 |
| lgbm_q | 30-60 | 458263 | 14451 | 7.3 | 4.2 | 16.8 | -1.6 | 56.3% | 79.8% | 18.4 | 2.4 | 36.8 |
| lgbm_q | 60-90 | 324647 | 11164 | 10.6 | 6.5 | 24.0 | -2.0 | 41.2% | 80.2% | 27.5 | 3.5 | 52.4 |
| lgbm_q | 90-180 | 578615 | 9456 | 13.8 | 8.5 | 31.1 | -2.8 | 32.8% | 79.8% | 35.2 | 4.6 | 68.1 |

## By horizon, per-run average

| model | horizon_bucket | n | n_runs | mae | median_ae | p90_ae | bias | within5 | coverage | width_median | pinball | interval_score |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| schedule | 0-15 | 246800 | 13493 | 30.7 | 14.7 | 69.0 | -30.6 | 25.8% | 3.4% | 0.0 | 15.3 | 306.9 |
| schedule | 15-30 | 285164 | 14187 | 32.8 | 15.1 | 72.7 | -32.2 | 26.7% | 3.6% | 0.0 | 16.4 | 327.9 |
| schedule | 30-60 | 458263 | 14451 | 33.8 | 15.1 | 77.0 | -32.2 | 28.5% | 4.3% | 0.0 | 16.9 | 337.7 |
| schedule | 60-90 | 324647 | 11164 | 41.2 | 19.5 | 95.7 | -38.3 | 22.2% | 3.4% | 0.0 | 20.6 | 411.7 |
| schedule | 90-180 | 578615 | 9456 | 45.5 | 21.2 | 107.0 | -41.5 | 18.6% | 2.6% | 0.0 | 22.8 | 455.5 |
| carry_forward | 0-15 | 246800 | 13493 | 3.6 | 2.8 | 6.6 | -2.7 | 82.8% | 16.0% | 0.0 | 1.8 | 36.5 |
| carry_forward | 15-30 | 285164 | 14187 | 6.9 | 5.4 | 12.0 | -3.3 | 60.4% | 8.0% | 0.0 | 3.4 | 68.7 |
| carry_forward | 30-60 | 458263 | 14451 | 10.8 | 8.7 | 19.5 | -3.6 | 43.6% | 5.0% | 0.0 | 5.4 | 108.1 |
| carry_forward | 60-90 | 324647 | 11164 | 16.5 | 13.4 | 30.3 | -4.0 | 27.8% | 2.9% | 0.0 | 8.3 | 165.3 |
| carry_forward | 90-180 | 578615 | 9456 | 21.8 | 17.2 | 40.8 | -4.0 | 21.7% | 2.2% | 0.0 | 10.9 | 218.3 |
| hist_recovery | 0-15 | 246800 | 13493 | 3.1 | 2.2 | 5.6 | -1.2 | 87.2% | 81.6% | 7.7 | 1.1 | 17.6 |
| hist_recovery | 15-30 | 285164 | 14187 | 5.9 | 4.6 | 10.2 | -1.6 | 67.8% | 79.0% | 15.5 | 2.0 | 32.0 |
| hist_recovery | 30-60 | 458263 | 14451 | 9.3 | 7.5 | 16.9 | -1.8 | 49.7% | 79.5% | 27.0 | 3.2 | 48.3 |
| hist_recovery | 60-90 | 324647 | 11164 | 14.2 | 11.4 | 26.0 | -2.4 | 32.8% | 79.3% | 42.1 | 4.7 | 71.1 |
| hist_recovery | 90-180 | 578615 | 9456 | 19.5 | 15.3 | 36.3 | -3.5 | 24.3% | 78.9% | 56.6 | 6.5 | 98.3 |
| lgbm_q | 0-15 | 246800 | 13493 | 2.8 | 2.0 | 5.2 | -0.9 | 87.5% | 78.4% | 6.6 | 1.0 | 15.3 |
| lgbm_q | 15-30 | 285164 | 14187 | 4.7 | 3.4 | 8.6 | -1.3 | 73.8% | 78.7% | 11.2 | 1.6 | 25.7 |
| lgbm_q | 30-60 | 458263 | 14451 | 6.9 | 5.0 | 13.4 | -1.4 | 60.1% | 79.4% | 17.0 | 2.4 | 36.4 |
| lgbm_q | 60-90 | 324647 | 11164 | 10.1 | 7.4 | 20.1 | -1.6 | 44.5% | 79.5% | 25.3 | 3.4 | 51.0 |
| lgbm_q | 90-180 | 578615 | 9456 | 13.7 | 9.9 | 27.7 | -2.3 | 34.6% | 79.1% | 33.4 | 4.6 | 69.1 |

## LightGBM vs carry-forward (paired, bootstrap by day)

| base | model | horizon_bucket | n | n_days | mae_base | mae_model | delta | pct | ci_lo | ci_hi |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| carry_forward | lgbm_q | 0-15 | 246800 | 10 | 3.3 | 2.5 | -0.8 | -25.3% | -0.9 | -0.8 |
| carry_forward | lgbm_q | 15-30 | 285164 | 10 | 6.7 | 4.6 | -2.2 | -31.9% | -2.2 | -2.1 |
| carry_forward | lgbm_q | 30-60 | 458263 | 10 | 11.4 | 7.3 | -4.1 | -35.8% | -4.2 | -3.9 |
| carry_forward | lgbm_q | 60-90 | 324647 | 10 | 17.4 | 10.6 | -6.8 | -38.9% | -7.1 | -6.5 |
| carry_forward | lgbm_q | 90-180 | 578615 | 10 | 22.2 | 13.8 | -8.4 | -37.9% | -8.7 | -8.2 |

## Window coverage (nominal 80%)

| horizon_bucket | n | nominal | empirical | width_median |
|---|---:|---:|---:|---:|
| 0-15 | 246800 | 80.0% | 79.1% | 5.5 |
| 15-30 | 285164 | 80.0% | 79.3% | 10.7 |
| 30-60 | 458263 | 80.0% | 79.8% | 18.4 |
| 60-90 | 324647 | 80.0% | 80.2% | 27.5 |
| 90-180 | 578615 | 80.0% | 79.8% | 35.2 |

## Revision stats

| n_targets | n_revisions | median_abs_rev | mean_abs_rev | share_large |
|---:|---:|---:|---:|---:|
| 278113 | 2218749 | 0.9 | 2.5 | 4.8% |

## Feature importance (gain)

| feature | gain_q10 | gain_q50 | gain_q90 | gain_mean |
|---|---:|---:|---:|---:|
| hist_delta_med | 1908148.3 | 5057349.6 | 848284.3 | 2604594.0 |
| hist_target_delay_med | 207776.0 | 698224.9 | 130615.3 | 345538.7 |
| d_last | 168540.4 | 434353.4 | 54697.1 | 219197.0 |
| horizon_min | 176636.5 | 186773.7 | 63083.3 | 142164.5 |
| hist_issue_delay_med | 68080.5 | 259573.3 | 36357.6 | 121337.1 |
| dwell_over_min | 25030.0 | 105629.2 | 15568.7 | 48742.6 |
| category | 49144.0 | 71867.6 | 16812.4 | 45941.3 |
| stops_ahead | 32679.2 | 76375.4 | 24920.2 | 44658.3 |
| hist_station_delay_med | 25434.8 | 67553.5 | 33245.0 | 42077.8 |
| stops_total | 33330.5 | 58725.3 | 17790.9 | 36615.6 |
| d_prev | 16120.4 | 62504.3 | 11444.9 | 30023.2 |
| progress | 35052.1 | 42992.2 | 8165.5 | 28736.6 |
| hist_n | 13989.6 | 40339.7 | 7011.2 | 20446.8 |
| sched_gap_min | 19624.7 | 27455.3 | 6373.0 | 17817.7 |
| hour_ist | 14358.9 | 27726.0 | 7599.4 | 16561.4 |
| d_trend | 5621.5 | 30657.3 | 6798.9 | 14359.2 |
| weekday | 8154.7 | 26413.8 | 7931.3 | 14166.6 |
| n_reported_so_far | 10488.2 | 25288.1 | 5854.6 | 13877.0 |
| issue_event | 608.6 | 9400.7 | 2560.1 | 4189.8 |
| target_day_offset | 2332.1 | 4079.6 | 891.2 | 2434.3 |
