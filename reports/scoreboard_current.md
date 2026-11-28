# Scoreboard — current champion lgbm_q_r20261127

- **Data source**: pjay-in/indian-railways-delays (NTES, CC BY 4.0), source=pjay_live
- **generated_at**: 2026-11-28T07:46:31+00:00
- **champion**: lgbm_q_r20261127
- **champion_dir**: models/lgbm_q_r20261127
- **promoted_at**: 2026-11-27T16:34:34+00:00
- **promotion_report**: reports/retrain_20261127T162216.md
- **features_version**: 2r20261127
- **split_dates**: train: 2026-10-08, 2026-11-08; calib: 2026-11-10, 2026-11-16; test: 2026-11-18, 2026-11-24
- **holdout**: split=test of the champion's own rolling retrain (never seen in fit or calibration)
- **rows**: holdout: 1768824; scored: 1768824
- **lag_assumption_min**: 2.0
- **evidence**: station-reported observations only
- **conformal_strata**: horizon_bucket, freshness
- **feature_set**: own
- **models**: lgbm_q: lgbm_q_r20261127
- **provenance**: recomputed by C38 from the champion's saved model + holdout features (same scoring code as jobs/train.py); table names match scoreboard_v2.json

**How to read this.** Every forecast predicts the *residual* r = (actual arrival delay at the target) - (delay at the last reported event, d_last); the ETA is scheduled arrival + d_last + predicted r. *Carry-forward* is the baseline that predicts r = 0 (the train keeps its current delay). Errors are in minutes, error = q50 - r, positive = predicted too late. MAE / median / p90 are of |error|; bias is mean error; within5 is the share of forecasts within 5 minutes. *Coverage* is the share of actual residuals inside the [q10, q90] interval (nominal 80%); width is q90 - q10. Pinball is the mean quantile loss over q10/q50/q90 and the interval score is the Gneiting-Raftery score of the 80% interval (lower is better for both). In paired comparisons delta = MAE(model) - MAE(base): negative means the model is better; the 95% CI comes from resampling whole service days. All models are scored on the same rows (common support).

## Overall (test)

| model | group | n | n_runs | mae | median_ae | p90_ae | bias | within5 | coverage | width_median | pinball | interval_score |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| schedule | all | 1343208 | 10955 | 46.9 | 22.0 | 118.0 | -45.8 | 16.4% | 2.0% | 0.0 | 23.5 | 469.5 |
| carry_forward | all | 1343208 | 10955 | 14.1 | 8.0 | 34.0 | -5.5 | 40.8% | 5.4% | 0.0 | 7.1 | 141.4 |
| hist_recovery | all | 1343208 | 10955 | 12.3 | 7.0 | 30.0 | -2.6 | 44.6% | 78.7% | 32.0 | 4.1 | 62.5 |
| lgbm_q | all | 1343208 | 10955 | 8.9 | 4.4 | 21.2 | -2.2 | 53.5% | 79.0% | 21.7 | 3.0 | 44.5 |

## By horizon (test)

| model | horizon_bucket | n | n_runs | mae | median_ae | p90_ae | bias | within5 | coverage | width_median | pinball | interval_score |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| schedule | 0-15 | 346981 | 10431 | 37.8 | 17.0 | 93.0 | -37.5 | 19.3% | 2.2% | 0.0 | 18.9 | 377.7 |
| schedule | 15-30 | 177119 | 10026 | 41.4 | 20.0 | 103.0 | -40.8 | 18.2% | 2.3% | 0.0 | 20.7 | 413.8 |
| schedule | 30-60 | 283100 | 10014 | 47.1 | 23.0 | 119.0 | -46.1 | 16.3% | 2.1% | 0.0 | 23.6 | 471.4 |
| schedule | 60-90 | 206847 | 7625 | 53.3 | 27.0 | 134.0 | -51.7 | 14.0% | 1.8% | 0.0 | 26.6 | 533.0 |
| schedule | 90-180 | 329161 | 6475 | 55.5 | 27.0 | 139.0 | -53.3 | 14.1% | 1.7% | 0.0 | 27.7 | 554.6 |
| carry_forward | 0-15 | 346981 | 10431 | 6.2 | 3.0 | 15.0 | -3.5 | 68.1% | 11.2% | 0.0 | 3.1 | 61.6 |
| carry_forward | 15-30 | 177119 | 10026 | 9.1 | 5.0 | 21.0 | -4.6 | 51.6% | 6.2% | 0.0 | 4.6 | 91.5 |
| carry_forward | 30-60 | 283100 | 10014 | 13.6 | 9.0 | 31.0 | -6.2 | 35.8% | 3.8% | 0.0 | 6.8 | 136.5 |
| carry_forward | 60-90 | 206847 | 7625 | 18.9 | 13.0 | 42.0 | -7.5 | 24.9% | 2.5% | 0.0 | 9.4 | 189.0 |
| carry_forward | 90-180 | 329161 | 6475 | 22.7 | 15.0 | 51.0 | -6.2 | 20.6% | 2.0% | 0.0 | 11.3 | 226.9 |
| hist_recovery | 0-15 | 346981 | 10431 | 5.4 | 3.0 | 13.0 | -1.8 | 72.6% | 80.9% | 14.0 | 1.9 | 30.9 |
| hist_recovery | 15-30 | 177119 | 10026 | 7.9 | 4.0 | 18.5 | -2.2 | 57.3% | 78.6% | 21.0 | 2.7 | 42.8 |
| hist_recovery | 30-60 | 283100 | 10014 | 11.7 | 7.0 | 26.5 | -2.5 | 40.5% | 78.3% | 32.8 | 3.9 | 59.2 |
| hist_recovery | 60-90 | 206847 | 7625 | 16.1 | 11.0 | 35.5 | -3.0 | 28.0% | 77.7% | 45.0 | 5.4 | 80.0 |
| hist_recovery | 90-180 | 329161 | 6475 | 20.0 | 14.0 | 44.0 | -3.6 | 22.3% | 77.5% | 55.4 | 6.6 | 98.2 |
| lgbm_q | 0-15 | 346981 | 10431 | 4.2 | 1.9 | 9.8 | -1.2 | 77.6% | 79.1% | 8.7 | 1.4 | 21.8 |
| lgbm_q | 15-30 | 177119 | 10026 | 5.9 | 3.1 | 13.7 | -1.6 | 65.7% | 79.2% | 13.7 | 2.0 | 30.5 |
| lgbm_q | 30-60 | 283100 | 10014 | 8.6 | 4.8 | 19.7 | -2.1 | 51.1% | 78.8% | 20.9 | 2.9 | 42.8 |
| lgbm_q | 60-90 | 206847 | 7625 | 11.5 | 6.9 | 25.9 | -2.7 | 39.2% | 78.8% | 28.5 | 3.8 | 56.9 |
| lgbm_q | 90-180 | 329161 | 6475 | 14.0 | 8.6 | 31.4 | -3.5 | 32.8% | 79.1% | 35.0 | 4.6 | 69.4 |

## By horizon, per-run average

| model | horizon_bucket | n | n_runs | mae | median_ae | p90_ae | bias | within5 | coverage | width_median | pinball | interval_score |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| schedule | 0-15 | 346981 | 10431 | 33.2 | 15.0 | 75.0 | -32.5 | 26.4% | 3.7% | 0.0 | 16.6 | 331.5 |
| schedule | 15-30 | 177119 | 10026 | 34.3 | 15.7 | 79.5 | -33.3 | 26.6% | 3.7% | 0.0 | 17.1 | 342.9 |
| schedule | 30-60 | 283100 | 10014 | 35.3 | 15.8 | 83.2 | -33.4 | 27.8% | 4.2% | 0.0 | 17.6 | 352.9 |
| schedule | 60-90 | 206847 | 7625 | 43.8 | 20.4 | 104.1 | -40.9 | 21.1% | 3.2% | 0.0 | 21.9 | 437.5 |
| schedule | 90-180 | 329161 | 6475 | 47.9 | 22.2 | 113.7 | -44.1 | 18.1% | 2.6% | 0.0 | 24.0 | 479.5 |
| carry_forward | 0-15 | 346981 | 10431 | 6.3 | 5.0 | 11.7 | -3.0 | 66.5% | 11.4% | 0.0 | 3.2 | 63.4 |
| carry_forward | 15-30 | 177119 | 10026 | 8.7 | 7.0 | 16.1 | -3.3 | 52.5% | 6.7% | 0.0 | 4.4 | 87.0 |
| carry_forward | 30-60 | 283100 | 10014 | 12.2 | 9.9 | 23.0 | -3.6 | 40.0% | 4.6% | 0.0 | 6.1 | 122.0 |
| carry_forward | 60-90 | 206847 | 7625 | 17.8 | 14.3 | 33.3 | -4.5 | 26.0% | 2.7% | 0.0 | 8.9 | 178.2 |
| carry_forward | 90-180 | 329161 | 6475 | 22.5 | 17.8 | 42.7 | -4.3 | 20.9% | 2.2% | 0.0 | 11.2 | 224.8 |
| hist_recovery | 0-15 | 346981 | 10431 | 5.7 | 4.5 | 10.7 | -1.7 | 70.9% | 80.2% | 15.8 | 2.0 | 32.3 |
| hist_recovery | 15-30 | 177119 | 10026 | 7.7 | 6.1 | 14.3 | -1.8 | 58.5% | 78.6% | 21.5 | 2.7 | 41.3 |
| hist_recovery | 30-60 | 283100 | 10014 | 10.6 | 8.7 | 19.9 | -2.0 | 45.4% | 79.5% | 31.5 | 3.6 | 54.4 |
| hist_recovery | 60-90 | 206847 | 7625 | 15.5 | 12.6 | 29.2 | -2.8 | 30.1% | 79.1% | 45.9 | 5.2 | 78.2 |
| hist_recovery | 90-180 | 329161 | 6475 | 20.2 | 15.8 | 38.3 | -4.1 | 23.2% | 78.1% | 57.8 | 6.7 | 101.1 |
| lgbm_q | 0-15 | 346981 | 10431 | 4.3 | 3.2 | 8.3 | -1.1 | 76.6% | 78.6% | 10.5 | 1.5 | 22.9 |
| lgbm_q | 15-30 | 177119 | 10026 | 5.6 | 4.2 | 11.2 | -1.3 | 67.6% | 78.5% | 13.9 | 1.9 | 29.0 |
| lgbm_q | 30-60 | 283100 | 10014 | 7.6 | 5.6 | 15.1 | -1.6 | 56.6% | 78.4% | 18.6 | 2.6 | 38.9 |
| lgbm_q | 60-90 | 206847 | 7625 | 10.8 | 8.0 | 21.6 | -2.1 | 42.4% | 78.3% | 26.5 | 3.6 | 53.9 |
| lgbm_q | 90-180 | 329161 | 6475 | 14.0 | 10.1 | 28.2 | -2.8 | 34.0% | 78.4% | 33.5 | 4.7 | 69.8 |

## LightGBM vs carry-forward (paired, bootstrap by day)

| base | model | horizon_bucket | n | n_days | mae_base | mae_model | delta | pct | ci_lo | ci_hi |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| carry_forward | lgbm_q | 0-15 | 346981 | 7 | 6.2 | 4.2 | -2.0 | -32.3% | -2.1 | -1.9 |
| carry_forward | lgbm_q | 15-30 | 177119 | 7 | 9.1 | 5.9 | -3.2 | -35.1% | -3.3 | -3.1 |
| carry_forward | lgbm_q | 30-60 | 283100 | 7 | 13.6 | 8.6 | -5.1 | -37.3% | -5.3 | -4.9 |
| carry_forward | lgbm_q | 60-90 | 206847 | 7 | 18.9 | 11.5 | -7.4 | -39.1% | -7.7 | -7.0 |
| carry_forward | lgbm_q | 90-180 | 329161 | 7 | 22.7 | 14.0 | -8.7 | -38.3% | -9.1 | -8.4 |

## Window coverage (nominal 80%)

| horizon_bucket | n | nominal | empirical | width_median |
|---|---:|---:|---:|---:|
| 0-15 | 346981 | 80.0% | 79.1% | 8.7 |
| 15-30 | 177119 | 80.0% | 79.2% | 13.7 |
| 30-60 | 283100 | 80.0% | 78.8% | 20.9 |
| 60-90 | 206847 | 80.0% | 78.8% | 28.5 |
| 90-180 | 329161 | 80.0% | 79.1% | 35.0 |

## By evidence freshness (test)

| model | freshness | n | n_runs | mae | median_ae | p90_ae | bias | within5 | coverage | width_median | pinball | interval_score |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| schedule | AGING | 335537 | 9937 | 47.2 | 22.0 | 119.0 | -46.1 | 16.4% | 2.0% | 0.0 | 23.6 | 472.3 |
| schedule | FRESH | 839405 | 10706 | 46.8 | 22.0 | 118.0 | -45.6 | 16.4% | 2.0% | 0.0 | 23.4 | 467.5 |
| schedule | STALE | 168266 | 8821 | 47.4 | 22.0 | 118.0 | -46.2 | 16.6% | 2.0% | 0.0 | 23.7 | 473.6 |
| carry_forward | AGING | 335537 | 9937 | 14.1 | 8.0 | 34.0 | -5.5 | 40.8% | 5.4% | 0.0 | 7.0 | 140.9 |
| carry_forward | FRESH | 839405 | 10706 | 14.1 | 8.0 | 34.0 | -5.5 | 40.9% | 5.4% | 0.0 | 7.1 | 141.2 |
| carry_forward | STALE | 168266 | 8821 | 14.3 | 8.0 | 35.0 | -5.6 | 40.6% | 5.3% | 0.0 | 7.2 | 143.4 |
| hist_recovery | AGING | 335537 | 9937 | 12.2 | 6.5 | 30.0 | -3.1 | 45.1% | 75.8% | 28.0 | 4.1 | 62.3 |
| hist_recovery | FRESH | 839405 | 10706 | 12.2 | 7.0 | 29.5 | -2.2 | 44.5% | 81.7% | 35.6 | 4.1 | 61.5 |
| hist_recovery | STALE | 168266 | 8821 | 12.8 | 7.0 | 31.0 | -3.7 | 44.2% | 70.1% | 23.7 | 4.4 | 67.8 |
| lgbm_q | AGING | 335537 | 9937 | 8.8 | 4.4 | 21.1 | -2.2 | 53.6% | 79.3% | 21.7 | 2.9 | 44.3 |
| lgbm_q | FRESH | 839405 | 10706 | 8.8 | 4.4 | 21.2 | -2.2 | 53.6% | 78.9% | 21.7 | 3.0 | 44.3 |
| lgbm_q | STALE | 168266 | 8821 | 9.0 | 4.4 | 21.6 | -2.4 | 53.4% | 78.8% | 21.5 | 3.0 | 45.4 |

## Window coverage by freshness and horizon

| freshness | horizon_bucket | n | nominal | empirical | width_median |
|---|---|---:|---:|---:|---:|
| AGING | 0-15 | 133219 | 80.0% | 79.3% | 10.0 |
| AGING | 15-30 | 37621 | 80.0% | 79.7% | 20.1 |
| AGING | 30-60 | 58856 | 80.0% | 79.2% | 26.2 |
| AGING | 60-90 | 45477 | 80.0% | 79.1% | 31.3 |
| AGING | 90-180 | 60364 | 80.0% | 79.3% | 36.4 |
| FRESH | 0-15 | 119880 | 80.0% | 79.1% | 5.8 |
| FRESH | 15-30 | 124947 | 80.0% | 79.2% | 11.1 |
| FRESH | 30-60 | 199680 | 80.0% | 78.8% | 18.2 |
| FRESH | 60-90 | 142989 | 80.0% | 78.7% | 26.8 |
| FRESH | 90-180 | 251909 | 80.0% | 79.0% | 34.4 |
| STALE | 0-15 | 93882 | 80.0% | 78.9% | 12.8 |
| STALE | 15-30 | 14551 | 80.0% | 77.9% | 26.3 |
| STALE | 30-60 | 24564 | 80.0% | 77.7% | 30.3 |
| STALE | 60-90 | 18381 | 80.0% | 79.2% | 34.5 |
| STALE | 90-180 | 16888 | 80.0% | 79.6% | 37.9 |

## Revision stats

| n_targets | n_revisions | median_abs_rev | mean_abs_rev | share_large |
|---:|---:|---:|---:|---:|
| 196577 | 1572247 | 1.6 | 3.5 | 8.3% |

## Feature importance (gain)

| feature | gain_q10 | gain_q50 | gain_q90 | gain_mean |
|---|---:|---:|---:|---:|
| hist_delta_med | 1911133.7 | 5046317.7 | 857041.1 | 2604830.8 |
| hist_target_delay_med | 211898.6 | 667633.4 | 125293.8 | 334941.9 |
| d_last | 166649.5 | 413022.4 | 52303.4 | 210658.4 |
| sched_gap_min | 193031.8 | 208067.2 | 65799.1 | 155632.7 |
| hist_issue_delay_med | 58392.5 | 238964.0 | 35379.2 | 110911.9 |
| dwell_over_min | 25225.4 | 102874.8 | 16879.2 | 48326.5 |
| hist_station_delay_med | 24610.4 | 78815.0 | 35607.3 | 46344.3 |
| stops_ahead | 33079.7 | 78815.1 | 25119.2 | 45671.3 |
| category | 46131.9 | 68945.5 | 16942.7 | 44006.7 |
| d_prev | 22208.7 | 68938.2 | 13992.0 | 35046.3 |
| stops_total | 31821.4 | 53905.1 | 15916.0 | 33880.8 |
| progress | 34385.0 | 40886.3 | 7636.3 | 27635.9 |
| hist_n | 13395.5 | 37540.2 | 6887.4 | 19274.3 |
| d_trend | 6224.1 | 30332.5 | 7350.1 | 14635.6 |
| hour_ist | 11313.2 | 23627.5 | 7647.1 | 14195.9 |
| n_reported_so_far | 9017.2 | 23874.8 | 5644.4 | 12845.5 |
| weekday | 6852.3 | 23600.7 | 6783.2 | 12412.1 |
| horizon_min | 5475.9 | 5968.6 | 2708.1 | 4717.5 |
| issue_event | 662.2 | 8750.6 | 2116.0 | 3843.0 |
| target_day_offset | 2672.6 | 4550.7 | 1066.0 | 2763.1 |
