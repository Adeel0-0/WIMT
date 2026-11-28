# SeqNet v1 (neural shadow) vs LightGBM champion

- **Data source**: pjay-in/indian-railways-delays (NTES, CC BY 4.0), source=pjay_live
- **generated_at**: 2026-11-27T08:26:40+00:00
- **features_version**: 2
- **split_dates**: train: 2026-10-08, 2026-11-04; calib: 2026-11-06, 2026-11-12; test: 2026-11-14, 2026-11-23
- **rows**: train: 2666503; calib: 1768537; test: 2496862; es: 400369
- **groups**: train: 399037; es: 60000
- **lag_assumption_min**: 2.0
- **ctx_features_present**: none (all null in this version)
- **own_history**: True
- **net**: d: 64; n_heads: 4; n_layers: 2; batch_groups: 1024; lr: 0.002; epochs: 20
- **best_epoch**: 16
- **seconds**: fit: 2127; events: 1; predict_calibrate: 32; wall: 2250
- **hardware**: CPU only (torch CPU build, 8 threads)
- **conformal_strata**: horizon_bucket, freshness
- **models**: seqnet: seqnet_v1; lgbm_q: lgbm_q_v2

**How to read this.** Every forecast predicts the *residual* r = (actual arrival delay at the target) - (delay at the last reported event, d_last); the ETA is scheduled arrival + d_last + predicted r. *Carry-forward* is the baseline that predicts r = 0 (the train keeps its current delay). Errors are in minutes, error = q50 - r, positive = predicted too late. MAE / median / p90 are of |error|; bias is mean error; within5 is the share of forecasts within 5 minutes. *Coverage* is the share of actual residuals inside the [q10, q90] interval (nominal 80%); width is q90 - q10. Pinball is the mean quantile loss over q10/q50/q90 and the interval score is the Gneiting-Raftery score of the 80% interval (lower is better for both). In paired comparisons delta = MAE(model) - MAE(base): negative means the model is better; the 95% CI comes from resampling whole service days. All models are scored on the same rows (common support).

## Overall (test)

| model | group | n | n_runs | mae | median_ae | p90_ae | bias | within5 | coverage | width_median | pinball | interval_score |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| carry_forward | all | 1893489 | 15592 | 14.0 | 8.0 | 34.0 | -5.3 | 41.1% | 5.4% | 0.0 | 7.0 | 139.9 |
| lgbm_q | all | 1893489 | 15592 | 8.8 | 4.4 | 21.1 | -1.9 | 53.4% | 79.7% | 22.3 | 2.9 | 44.1 |
| seqnet | all | 1893489 | 15592 | 8.8 | 4.4 | 20.8 | -1.9 | 53.5% | 79.5% | 21.6 | 2.9 | 43.9 |

## Paired MAE, overall (bootstrap by day)

| base | model | group | n | n_days | mae_base | mae_model | delta | pct | ci_lo | ci_hi |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| carry_forward | seqnet | all | 1893489 | 10 | 14.0 | 8.8 | -5.2 | -37.4% | -5.4 | -5.0 |
| lgbm_q | seqnet | all | 1893489 | 10 | 8.8 | 8.8 | -0.1 | -0.8% | -0.1 | -0.0 |

## By horizon (test)

| model | horizon_bucket | n | n_runs | mae | median_ae | p90_ae | bias | within5 | coverage | width_median | pinball | interval_score |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| carry_forward | 0-15 | 489764 | 14827 | 6.1 | 3.0 | 15.0 | -3.5 | 68.3% | 11.2% | 0.0 | 3.1 | 61.1 |
| carry_forward | 15-30 | 250367 | 14237 | 9.0 | 5.0 | 21.0 | -4.5 | 51.9% | 6.2% | 0.0 | 4.5 | 90.5 |
| carry_forward | 30-60 | 399493 | 14203 | 13.5 | 8.0 | 31.0 | -6.0 | 36.2% | 3.8% | 0.0 | 6.7 | 134.7 |
| carry_forward | 60-90 | 291000 | 10897 | 18.6 | 13.0 | 42.0 | -7.2 | 25.3% | 2.5% | 0.0 | 9.3 | 186.3 |
| carry_forward | 90-180 | 462865 | 9246 | 22.5 | 15.0 | 50.0 | -5.9 | 20.7% | 1.9% | 0.0 | 11.3 | 225.1 |
| lgbm_q | 0-15 | 489764 | 14827 | 4.2 | 2.0 | 9.8 | -1.1 | 77.4% | 79.4% | 8.8 | 1.4 | 21.9 |
| lgbm_q | 15-30 | 250367 | 14237 | 5.9 | 3.1 | 13.7 | -1.4 | 65.6% | 79.4% | 13.8 | 2.0 | 30.5 |
| lgbm_q | 30-60 | 399493 | 14203 | 8.5 | 4.8 | 19.5 | -1.8 | 51.2% | 79.9% | 21.5 | 2.8 | 42.3 |
| lgbm_q | 60-90 | 291000 | 10897 | 11.4 | 7.0 | 25.8 | -2.2 | 39.0% | 80.2% | 29.5 | 3.8 | 56.3 |
| lgbm_q | 90-180 | 462865 | 9246 | 14.0 | 8.7 | 31.5 | -2.9 | 32.3% | 79.7% | 35.6 | 4.6 | 69.0 |
| seqnet | 0-15 | 489764 | 14827 | 4.2 | 2.0 | 9.6 | -1.1 | 77.4% | 79.3% | 9.0 | 1.4 | 22.0 |
| seqnet | 15-30 | 250367 | 14237 | 5.9 | 3.1 | 13.4 | -1.4 | 65.9% | 79.4% | 13.5 | 2.0 | 30.4 |
| seqnet | 30-60 | 399493 | 14203 | 8.4 | 4.8 | 19.1 | -1.8 | 51.5% | 79.7% | 21.0 | 2.8 | 42.1 |
| seqnet | 60-90 | 291000 | 10897 | 11.3 | 6.9 | 25.4 | -2.3 | 39.1% | 79.8% | 29.0 | 3.7 | 55.8 |
| seqnet | 90-180 | 462865 | 9246 | 13.9 | 8.6 | 31.1 | -2.9 | 32.2% | 79.5% | 35.2 | 4.6 | 68.3 |

## SeqNet vs carry-forward (paired, bootstrap by day)

| base | model | horizon_bucket | n | n_days | mae_base | mae_model | delta | pct | ci_lo | ci_hi |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| carry_forward | seqnet | 0-15 | 489764 | 10 | 6.1 | 4.2 | -1.9 | -31.7% | -2.0 | -1.9 |
| carry_forward | seqnet | 15-30 | 250367 | 10 | 9.0 | 5.9 | -3.2 | -35.0% | -3.3 | -3.1 |
| carry_forward | seqnet | 30-60 | 399493 | 10 | 13.5 | 8.4 | -5.1 | -37.7% | -5.3 | -4.9 |
| carry_forward | seqnet | 60-90 | 291000 | 10 | 18.6 | 11.3 | -7.3 | -39.3% | -7.6 | -7.0 |
| carry_forward | seqnet | 90-180 | 462865 | 10 | 22.5 | 13.9 | -8.6 | -38.3% | -8.9 | -8.4 |

## SeqNet vs lgbm_q (paired, bootstrap by day)

| base | model | horizon_bucket | n | n_days | mae_base | mae_model | delta | pct | ci_lo | ci_hi |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| lgbm_q | seqnet | 0-15 | 489764 | 10 | 4.2 | 4.2 | 0.0 | +0.0% | -0.0 | 0.0 |
| lgbm_q | seqnet | 15-30 | 250367 | 10 | 5.9 | 5.9 | -0.0 | -0.7% | -0.1 | -0.0 |
| lgbm_q | seqnet | 30-60 | 399493 | 10 | 8.5 | 8.4 | -0.1 | -1.1% | -0.1 | -0.1 |
| lgbm_q | seqnet | 60-90 | 291000 | 10 | 11.4 | 11.3 | -0.1 | -1.0% | -0.2 | -0.1 |
| lgbm_q | seqnet | 90-180 | 462865 | 10 | 14.0 | 13.9 | -0.1 | -0.8% | -0.2 | -0.0 |

## SeqNet window coverage (nominal 80%)

| horizon_bucket | n | nominal | empirical | width_median |
|---|---:|---:|---:|---:|
| 0-15 | 489764 | 80.0% | 79.3% | 9.0 |
| 15-30 | 250367 | 80.0% | 79.4% | 13.5 |
| 30-60 | 399493 | 80.0% | 79.7% | 21.0 |
| 60-90 | 291000 | 80.0% | 79.8% | 29.0 |
| 90-180 | 462865 | 80.0% | 79.5% | 35.2 |

## SeqNet coverage by freshness

| freshness | n | nominal | empirical | width_median |
|---|---:|---:|---:|---:|
| AGING | 473933 | 80.0% | 79.7% | 21.7 |
| FRESH | 1182485 | 80.0% | 79.4% | 21.5 |
| STALE | 237071 | 80.0% | 79.7% | 21.8 |

## By evidence freshness (test)

| model | freshness | n | n_runs | mae | median_ae | p90_ae | bias | within5 | coverage | width_median | pinball | interval_score |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| carry_forward | AGING | 473933 | 14141 | 14.0 | 8.0 | 34.0 | -5.4 | 41.0% | 5.4% | 0.0 | 7.0 | 139.8 |
| carry_forward | FRESH | 1182485 | 15223 | 14.0 | 8.0 | 34.0 | -5.3 | 41.1% | 5.4% | 0.0 | 7.0 | 139.7 |
| carry_forward | STALE | 237071 | 12495 | 14.1 | 8.0 | 34.0 | -5.3 | 41.1% | 5.4% | 0.0 | 7.0 | 140.6 |
| lgbm_q | AGING | 473933 | 14141 | 8.8 | 4.4 | 21.1 | -1.9 | 53.4% | 79.9% | 22.4 | 2.9 | 44.0 |
| lgbm_q | FRESH | 1182485 | 15223 | 8.8 | 4.4 | 21.1 | -1.9 | 53.4% | 79.6% | 22.3 | 2.9 | 44.0 |
| lgbm_q | STALE | 237071 | 12495 | 8.9 | 4.5 | 21.3 | -2.0 | 53.2% | 79.8% | 22.4 | 3.0 | 45.0 |
| seqnet | AGING | 473933 | 14141 | 8.7 | 4.5 | 20.7 | -1.8 | 53.4% | 79.7% | 21.7 | 2.9 | 43.7 |
| seqnet | FRESH | 1182485 | 15223 | 8.7 | 4.4 | 20.8 | -1.9 | 53.5% | 79.4% | 21.5 | 2.9 | 43.8 |
| seqnet | STALE | 237071 | 12495 | 8.9 | 4.5 | 21.1 | -2.0 | 53.2% | 79.7% | 21.8 | 3.0 | 44.8 |

## Revision stats

| model | n_targets | n_revisions | median_abs_rev | mean_abs_rev | share_large |
|---|---:|---:|---:|---:|---:|
| lgbm_q | 278113 | 2218749 | 1.5 | 3.5 | 8.3% |
| seqnet | 278113 | 2218749 | 1.5 | 3.4 | 7.6% |

## SeqNet raw vs calibrated (test)

| model | group | n | n_runs | mae | median_ae | p90_ae | bias | within5 | coverage | width_median | pinball | interval_score |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| seqnet_raw | all | 1893489 | 15592 | 8.8 | 4.4 | 20.8 | -1.9 | 53.5% | 77.5% | 20.2 | 2.9 | 44.0 |
| seqnet | all | 1893489 | 15592 | 8.8 | 4.4 | 20.8 | -1.9 | 53.5% | 79.5% | 21.6 | 2.9 | 43.9 |

## Training curve (pinball on r)

| epoch | train_pinball | valid_pinball | lr | seconds |
|---:|---:|---:|---:|---:|
| 1 | 3.6 | 3.2 | 0.0 | 81.1 |
| 2 | 2.9 | 3.1 | 0.0 | 80.1 |
| 3 | 2.9 | 3.3 | 0.0 | 111.4 |
| 4 | 2.8 | 3.1 | 0.0 | 216.9 |
| 5 | 2.8 | 3.0 | 0.0 | 342.3 |
| 6 | 2.8 | 2.9 | 0.0 | 203.9 |
| 7 | 2.7 | 2.9 | 0.0 | 191.7 |
| 8 | 2.7 | 2.9 | 0.0 | 86.6 |
| 9 | 2.7 | 2.9 | 0.0 | 84.7 |
| 10 | 2.7 | 2.9 | 0.0 | 87.3 |
| 11 | 2.7 | 2.9 | 0.0 | 86.7 |
| 12 | 2.6 | 2.9 | 0.0 | 87.8 |
| 13 | 2.6 | 2.9 | 0.0 | 83.1 |
| 14 | 2.6 | 2.9 | 0.0 | 85.6 |
| 15 | 2.6 | 2.9 | 0.0 | 91.9 |
| 16 | 2.6 | 2.9 | 0.0 | 93.1 |
| 17 | 2.6 | 2.9 | 0.0 | 100.7 |
