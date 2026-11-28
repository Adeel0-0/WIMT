# Rail ETA evaluation

- **Data source**: pjay-in/indian-railways-delays (NTES, CC BY 4.0), source=pjay_live
- **generated_at**: 2026-11-27T07:59:59+00:00
- **features_version**: 3
- **split_dates**: train: 2026-10-08, 2026-11-04; calib: 2026-11-06, 2026-11-12; test: 2026-11-14, 2026-11-23
- **rows**: train: 6000000; calib: 1768537; test: 2496862
- **lag_assumption_min**: 2.0
- **evidence**: station-reported observations only
- **conformal_strata**: horizon_bucket, freshness
- **feature_set**: own
- **models**: lgbm_q: lgbm_q_v3_own

**How to read this.** Every forecast predicts the *residual* r = (actual arrival delay at the target) - (delay at the last reported event, d_last); the ETA is scheduled arrival + d_last + predicted r. *Carry-forward* is the baseline that predicts r = 0 (the train keeps its current delay). Errors are in minutes, error = q50 - r, positive = predicted too late. MAE / median / p90 are of |error|; bias is mean error; within5 is the share of forecasts within 5 minutes. *Coverage* is the share of actual residuals inside the [q10, q90] interval (nominal 80%); width is q90 - q10. Pinball is the mean quantile loss over q10/q50/q90 and the interval score is the Gneiting-Raftery score of the 80% interval (lower is better for both). In paired comparisons delta = MAE(model) - MAE(base): negative means the model is better; the 95% CI comes from resampling whole service days. All models are scored on the same rows (common support).

## Overall (test)

| model | group | n | n_runs | mae | median_ae | p90_ae | bias | within5 | coverage | width_median | pinball | interval_score |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| schedule | all | 1893489 | 15592 | 45.1 | 22.0 | 112.0 | -43.9 | 16.6% | 2.0% | 0.0 | 22.6 | 451.4 |
| carry_forward | all | 1893489 | 15592 | 14.0 | 8.0 | 34.0 | -5.3 | 41.1% | 5.4% | 0.0 | 7.0 | 139.9 |
| hist_recovery | all | 1893489 | 15592 | 12.1 | 7.0 | 29.0 | -2.4 | 45.0% | 79.1% | 32.0 | 4.1 | 61.8 |
| lgbm_q | all | 1893489 | 15592 | 8.8 | 4.4 | 21.1 | -1.9 | 53.4% | 79.7% | 22.3 | 2.9 | 44.1 |

## By horizon (test)

| model | horizon_bucket | n | n_runs | mae | median_ae | p90_ae | bias | within5 | coverage | width_median | pinball | interval_score |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| schedule | 0-15 | 489764 | 14827 | 36.6 | 17.0 | 89.0 | -36.2 | 19.3% | 2.2% | 0.0 | 18.3 | 365.6 |
| schedule | 15-30 | 250367 | 14237 | 40.0 | 19.0 | 98.0 | -39.4 | 18.4% | 2.2% | 0.0 | 20.0 | 399.6 |
| schedule | 30-60 | 399493 | 14203 | 45.2 | 22.0 | 112.0 | -44.1 | 16.6% | 2.1% | 0.0 | 22.6 | 452.0 |
| schedule | 60-90 | 291000 | 10897 | 51.3 | 26.0 | 127.0 | -49.6 | 14.2% | 1.7% | 0.0 | 25.6 | 512.7 |
| schedule | 90-180 | 462865 | 9246 | 53.1 | 26.0 | 132.0 | -50.8 | 14.2% | 1.7% | 0.0 | 26.6 | 531.2 |
| carry_forward | 0-15 | 489764 | 14827 | 6.1 | 3.0 | 15.0 | -3.5 | 68.3% | 11.2% | 0.0 | 3.1 | 61.1 |
| carry_forward | 15-30 | 250367 | 14237 | 9.0 | 5.0 | 21.0 | -4.5 | 51.9% | 6.2% | 0.0 | 4.5 | 90.5 |
| carry_forward | 30-60 | 399493 | 14203 | 13.5 | 8.0 | 31.0 | -6.0 | 36.2% | 3.8% | 0.0 | 6.7 | 134.7 |
| carry_forward | 60-90 | 291000 | 10897 | 18.6 | 13.0 | 42.0 | -7.2 | 25.3% | 2.5% | 0.0 | 9.3 | 186.3 |
| carry_forward | 90-180 | 462865 | 9246 | 22.5 | 15.0 | 50.0 | -5.9 | 20.7% | 1.9% | 0.0 | 11.3 | 225.1 |
| hist_recovery | 0-15 | 489764 | 14827 | 5.4 | 3.0 | 13.0 | -1.8 | 72.8% | 81.0% | 14.0 | 1.9 | 30.7 |
| hist_recovery | 15-30 | 250367 | 14237 | 7.8 | 4.0 | 18.0 | -2.0 | 57.7% | 79.0% | 21.0 | 2.7 | 42.3 |
| hist_recovery | 30-60 | 399493 | 14203 | 11.5 | 7.0 | 26.0 | -2.2 | 40.9% | 78.8% | 32.8 | 3.9 | 58.3 |
| hist_recovery | 60-90 | 291000 | 10897 | 15.9 | 11.0 | 35.0 | -2.6 | 28.4% | 78.0% | 44.8 | 5.3 | 78.8 |
| hist_recovery | 90-180 | 462865 | 9246 | 19.8 | 14.0 | 44.0 | -3.2 | 22.7% | 78.0% | 55.0 | 6.6 | 97.6 |
| lgbm_q | 0-15 | 489764 | 14827 | 4.2 | 2.0 | 9.8 | -1.1 | 77.4% | 79.4% | 8.8 | 1.4 | 21.9 |
| lgbm_q | 15-30 | 250367 | 14237 | 5.9 | 3.1 | 13.7 | -1.4 | 65.6% | 79.4% | 13.8 | 2.0 | 30.5 |
| lgbm_q | 30-60 | 399493 | 14203 | 8.5 | 4.8 | 19.5 | -1.8 | 51.2% | 79.9% | 21.5 | 2.8 | 42.3 |
| lgbm_q | 60-90 | 291000 | 10897 | 11.4 | 7.0 | 25.8 | -2.2 | 39.0% | 80.2% | 29.5 | 3.8 | 56.3 |
| lgbm_q | 90-180 | 462865 | 9246 | 14.0 | 8.7 | 31.5 | -2.9 | 32.3% | 79.7% | 35.6 | 4.6 | 69.0 |

## By horizon, per-run average

| model | horizon_bucket | n | n_runs | mae | median_ae | p90_ae | bias | within5 | coverage | width_median | pinball | interval_score |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| schedule | 0-15 | 489764 | 14827 | 32.2 | 14.9 | 72.0 | -31.6 | 26.7% | 3.8% | 0.0 | 16.1 | 322.5 |
| schedule | 15-30 | 250367 | 14237 | 33.6 | 15.3 | 75.1 | -32.5 | 26.9% | 3.7% | 0.0 | 16.8 | 336.2 |
| schedule | 30-60 | 399493 | 14203 | 34.3 | 15.5 | 78.7 | -32.4 | 28.0% | 4.3% | 0.0 | 17.2 | 343.0 |
| schedule | 60-90 | 291000 | 10897 | 42.0 | 19.8 | 96.9 | -38.9 | 21.7% | 3.3% | 0.0 | 21.0 | 419.6 |
| schedule | 90-180 | 462865 | 9246 | 46.0 | 21.5 | 107.8 | -41.9 | 18.5% | 2.6% | 0.0 | 23.0 | 459.8 |
| carry_forward | 0-15 | 489764 | 14827 | 6.4 | 5.0 | 11.6 | -3.0 | 66.9% | 11.4% | 0.0 | 3.2 | 63.7 |
| carry_forward | 15-30 | 250367 | 14237 | 8.8 | 7.0 | 15.9 | -3.3 | 52.9% | 6.7% | 0.0 | 4.4 | 87.6 |
| carry_forward | 30-60 | 399493 | 14203 | 12.2 | 9.9 | 22.6 | -3.5 | 40.0% | 4.6% | 0.0 | 6.1 | 122.0 |
| carry_forward | 60-90 | 291000 | 10897 | 17.6 | 14.2 | 32.6 | -4.0 | 26.4% | 2.8% | 0.0 | 8.8 | 176.0 |
| carry_forward | 90-180 | 462865 | 9246 | 22.2 | 17.5 | 41.8 | -3.8 | 21.3% | 2.1% | 0.0 | 11.1 | 222.3 |
| hist_recovery | 0-15 | 489764 | 14827 | 5.7 | 4.4 | 10.5 | -1.7 | 71.1% | 80.5% | 15.7 | 2.1 | 33.0 |
| hist_recovery | 15-30 | 250367 | 14237 | 7.7 | 6.0 | 14.1 | -1.8 | 58.7% | 79.0% | 21.7 | 2.7 | 42.2 |
| hist_recovery | 30-60 | 399493 | 14203 | 10.6 | 8.5 | 19.8 | -1.9 | 45.7% | 79.7% | 31.6 | 3.6 | 54.9 |
| hist_recovery | 60-90 | 291000 | 10897 | 15.3 | 12.4 | 28.3 | -2.5 | 30.5% | 79.4% | 45.6 | 5.1 | 77.3 |
| hist_recovery | 90-180 | 462865 | 9246 | 20.0 | 15.5 | 37.2 | -3.7 | 23.6% | 78.7% | 57.8 | 6.7 | 100.7 |
| lgbm_q | 0-15 | 489764 | 14827 | 4.4 | 3.2 | 8.3 | -1.1 | 76.5% | 78.6% | 10.6 | 1.5 | 23.8 |
| lgbm_q | 15-30 | 250367 | 14237 | 5.8 | 4.1 | 11.2 | -1.3 | 67.5% | 78.6% | 14.0 | 2.0 | 30.5 |
| lgbm_q | 30-60 | 399493 | 14203 | 7.7 | 5.5 | 15.2 | -1.4 | 56.7% | 79.5% | 19.1 | 2.6 | 39.7 |
| lgbm_q | 60-90 | 291000 | 10897 | 10.8 | 7.9 | 21.6 | -1.6 | 42.6% | 79.5% | 27.1 | 3.6 | 54.1 |
| lgbm_q | 90-180 | 462865 | 9246 | 14.0 | 10.0 | 28.6 | -2.4 | 34.0% | 78.9% | 33.8 | 4.7 | 70.5 |

## LightGBM vs carry-forward (paired, bootstrap by day)

| base | model | horizon_bucket | n | n_days | mae_base | mae_model | delta | pct | ci_lo | ci_hi |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| carry_forward | lgbm_q | 0-15 | 489764 | 10 | 6.1 | 4.2 | -1.9 | -31.7% | -2.0 | -1.9 |
| carry_forward | lgbm_q | 15-30 | 250367 | 10 | 9.0 | 5.9 | -3.1 | -34.5% | -3.2 | -3.0 |
| carry_forward | lgbm_q | 30-60 | 399493 | 10 | 13.5 | 8.5 | -5.0 | -37.0% | -5.2 | -4.8 |
| carry_forward | lgbm_q | 60-90 | 291000 | 10 | 18.6 | 11.4 | -7.2 | -38.7% | -7.5 | -6.9 |
| carry_forward | lgbm_q | 90-180 | 462865 | 10 | 22.5 | 14.0 | -8.5 | -37.8% | -8.8 | -8.2 |

## Window coverage (nominal 80%)

| horizon_bucket | n | nominal | empirical | width_median |
|---|---:|---:|---:|---:|
| 0-15 | 489764 | 80.0% | 79.4% | 8.8 |
| 15-30 | 250367 | 80.0% | 79.4% | 13.8 |
| 30-60 | 399493 | 80.0% | 79.9% | 21.5 |
| 60-90 | 291000 | 80.0% | 80.2% | 29.5 |
| 90-180 | 462865 | 80.0% | 79.7% | 35.6 |

## By evidence freshness (test)

| model | freshness | n | n_runs | mae | median_ae | p90_ae | bias | within5 | coverage | width_median | pinball | interval_score |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| schedule | AGING | 473933 | 14141 | 45.2 | 22.0 | 112.0 | -44.0 | 16.7% | 2.0% | 0.0 | 22.6 | 452.5 |
| schedule | FRESH | 1182485 | 15223 | 45.0 | 22.0 | 111.0 | -43.8 | 16.6% | 2.0% | 0.0 | 22.5 | 450.1 |
| schedule | STALE | 237071 | 12495 | 45.6 | 22.0 | 113.0 | -44.4 | 16.7% | 2.0% | 0.0 | 22.8 | 455.7 |
| carry_forward | AGING | 473933 | 14141 | 14.0 | 8.0 | 34.0 | -5.4 | 41.0% | 5.4% | 0.0 | 7.0 | 139.8 |
| carry_forward | FRESH | 1182485 | 15223 | 14.0 | 8.0 | 34.0 | -5.3 | 41.1% | 5.4% | 0.0 | 7.0 | 139.7 |
| carry_forward | STALE | 237071 | 12495 | 14.1 | 8.0 | 34.0 | -5.3 | 41.1% | 5.4% | 0.0 | 7.0 | 140.6 |
| hist_recovery | AGING | 473933 | 14141 | 12.1 | 6.0 | 30.0 | -2.9 | 45.4% | 76.0% | 28.0 | 4.1 | 61.7 |
| hist_recovery | FRESH | 1182485 | 15223 | 12.1 | 7.0 | 29.0 | -1.9 | 44.9% | 82.0% | 35.6 | 4.0 | 60.9 |
| hist_recovery | STALE | 237071 | 12495 | 12.5 | 7.0 | 31.0 | -3.4 | 44.9% | 70.8% | 23.5 | 4.3 | 66.5 |
| lgbm_q | AGING | 473933 | 14141 | 8.8 | 4.4 | 21.1 | -1.9 | 53.4% | 79.9% | 22.4 | 2.9 | 44.0 |
| lgbm_q | FRESH | 1182485 | 15223 | 8.8 | 4.4 | 21.1 | -1.9 | 53.4% | 79.6% | 22.3 | 2.9 | 44.0 |
| lgbm_q | STALE | 237071 | 12495 | 8.9 | 4.5 | 21.3 | -2.0 | 53.2% | 79.8% | 22.4 | 3.0 | 45.0 |

## Window coverage by freshness and horizon

| freshness | horizon_bucket | n | nominal | empirical | width_median |
|---|---|---:|---:|---:|---:|
| AGING | 0-15 | 188546 | 80.0% | 79.5% | 10.1 |
| AGING | 15-30 | 53165 | 80.0% | 79.9% | 20.3 |
| AGING | 30-60 | 82901 | 80.0% | 80.1% | 26.8 |
| AGING | 60-90 | 63965 | 80.0% | 80.3% | 32.4 |
| AGING | 90-180 | 85356 | 80.0% | 79.9% | 37.2 |
| FRESH | 0-15 | 168861 | 80.0% | 79.1% | 5.8 |
| FRESH | 15-30 | 176700 | 80.0% | 79.3% | 11.1 |
| FRESH | 30-60 | 282080 | 80.0% | 79.8% | 18.7 |
| FRESH | 60-90 | 201073 | 80.0% | 80.2% | 27.7 |
| FRESH | 90-180 | 353771 | 80.0% | 79.6% | 35.1 |
| STALE | 0-15 | 132357 | 80.0% | 79.4% | 13.1 |
| STALE | 15-30 | 20502 | 80.0% | 79.4% | 27.0 |
| STALE | 30-60 | 34512 | 80.0% | 80.3% | 31.8 |
| STALE | 60-90 | 25962 | 80.0% | 80.5% | 35.7 |
| STALE | 90-180 | 23738 | 80.0% | 80.4% | 38.6 |

## Revision stats

| n_targets | n_revisions | median_abs_rev | mean_abs_rev | share_large |
|---:|---:|---:|---:|---:|
| 278113 | 2218749 | 1.5 | 3.5 | 8.3% |

## Feature importance (gain)

| feature | gain_q10 | gain_q50 | gain_q90 | gain_mean |
|---|---:|---:|---:|---:|
| hist_delta_med | 1909620.5 | 5080077.4 | 851920.5 | 2613872.8 |
| hist_target_delay_med | 209969.6 | 675134.6 | 128023.5 | 337709.2 |
| d_last | 168610.7 | 424639.6 | 53881.1 | 215710.5 |
| sched_gap_min | 192062.9 | 215871.4 | 67519.1 | 158484.4 |
| hist_issue_delay_med | 57381.4 | 249964.5 | 34730.7 | 114025.5 |
| dwell_over_min | 25709.0 | 107763.6 | 16242.6 | 49905.1 |
| stops_ahead | 32471.4 | 80451.1 | 23776.4 | 45566.3 |
| hist_station_delay_med | 24259.6 | 75943.7 | 34198.4 | 44800.6 |
| category | 47616.7 | 68357.9 | 15910.2 | 43961.6 |
| stops_total | 31514.3 | 55263.6 | 17232.0 | 34670.0 |
| d_prev | 21497.6 | 66266.7 | 12842.7 | 33535.6 |
| progress | 36869.6 | 45580.4 | 8153.9 | 30201.3 |
| hist_n | 14052.9 | 41176.2 | 6784.2 | 20671.1 |
| hour_ist | 12147.4 | 27557.4 | 7354.9 | 15686.6 |
| d_trend | 5232.4 | 31373.8 | 9004.1 | 15203.4 |
| weekday | 7768.9 | 27743.5 | 7829.2 | 14447.2 |
| n_reported_so_far | 10233.2 | 25836.4 | 5237.7 | 13769.1 |
| horizon_min | 5761.7 | 5261.0 | 2439.4 | 4487.4 |
| issue_event | 597.8 | 7815.3 | 2195.3 | 3536.1 |
| target_day_offset | 2559.3 | 4151.0 | 922.3 | 2544.2 |
