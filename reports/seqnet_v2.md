# SeqNet seqnet_v2 (neural shadow) vs champion lgbm_q_v2

- **Data source**: pjay-in/indian-railways-delays (NTES, CC BY 4.0), source=pjay_live
- **generated_at**: 2026-11-27T14:41:48+00:00
- **features_version**: 2
- **split_dates**: train: 2026-10-08, 2026-11-04; test: 2026-11-14, 2026-11-23
- **rows**: train: 6374863; test: 2496862
- **groups**: train: 954468; es: 60000
- **lag_assumption_min**: 2.0
- **ctx_features_present**: none (all null in this version)
- **own_history**: True
- **net**: d: 128; n_heads: 4; n_layers: 3; batch_groups: 2048; lr: 0.002; epochs: 24; patience: 24; max_minutes: 60.0
- **best_epoch**: 8
- **epochs_run**: 24
- **seconds**: fit: 1069; events: 1; predict_calibrate: 36; wall: 1252
- **hardware**: NVIDIA GeForce RTX 3060 Laptop GPU (torch 2.15.0+cu132, CUDA 13.2, AMP bfloat16)
- **device_info**: device: cuda; amp: bfloat16; gpu: NVIDIA GeForce RTX 3060 Laptop GPU; torch: 2.15.0+cu132; cuda: 13.2; gpu_peak_allocated_mb: 485; gpu_peak_reserved_mb: 740
- **conformal_strata**: horizon_bucket, freshness
- **models**: seqnet: seqnet_v2; lgbm_q: lgbm_q_v2; compare: seqnet_v1

**How to read this.** Every forecast predicts the *residual* r = (actual arrival delay at the target) - (delay at the last reported event, d_last); the ETA is scheduled arrival + d_last + predicted r. *Carry-forward* is the baseline that predicts r = 0 (the train keeps its current delay). Errors are in minutes, error = q50 - r, positive = predicted too late. MAE / median / p90 are of |error|; bias is mean error; within5 is the share of forecasts within 5 minutes. *Coverage* is the share of actual residuals inside the [q10, q90] interval (nominal 80%); width is q90 - q10. Pinball is the mean quantile loss over q10/q50/q90 and the interval score is the Gneiting-Raftery score of the 80% interval (lower is better for both). In paired comparisons delta = MAE(model) - MAE(base): negative means the model is better; the 95% CI comes from resampling whole service days. All models are scored on the same rows (common support).

## Overall (test)

| model | group | n | n_runs | mae | median_ae | p90_ae | bias | within5 | coverage | width_median | pinball | interval_score |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| carry_forward | all | 1893489 | 15592 | 14.0 | 8.0 | 34.0 | -5.3 | 41.1% | 5.4% | 0.0 | 7.0 | 139.9 |
| lgbm_q | all | 1893489 | 15592 | 8.8 | 4.4 | 21.1 | -1.9 | 53.4% | 79.7% | 22.3 | 2.9 | 44.1 |
| seqnet_v1 | all | 1893489 | 15592 | 8.8 | 4.4 | 20.8 | -1.9 | 53.5% | 79.5% | 21.6 | 2.9 | 43.9 |
| seqnet_v2 | all | 1893489 | 15592 | 8.7 | 4.4 | 20.8 | -2.6 | 53.9% | 79.5% | 21.2 | 2.9 | 43.7 |

## Paired MAE, overall (bootstrap by day)

| base | model | group | n | n_days | mae_base | mae_model | delta | pct | ci_lo | ci_hi |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| carry_forward | seqnet_v2 | all | 1893489 | 10 | 14.0 | 8.7 | -5.3 | -37.5% | -5.4 | -5.1 |
| lgbm_q | seqnet_v2 | all | 1893489 | 10 | 8.8 | 8.7 | -0.1 | -1.1% | -0.1 | -0.1 |
| seqnet_v1 | seqnet_v2 | all | 1893489 | 10 | 8.8 | 8.7 | -0.0 | -0.3% | -0.0 | -0.0 |
| lgbm_q | seqnet_v1 | all | 1893489 | 10 | 8.8 | 8.8 | -0.1 | -0.8% | -0.1 | -0.0 |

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
| seqnet_v1 | 0-15 | 489764 | 14827 | 4.2 | 2.0 | 9.6 | -1.1 | 77.4% | 79.4% | 9.0 | 1.4 | 22.0 |
| seqnet_v1 | 15-30 | 250367 | 14237 | 5.9 | 3.1 | 13.4 | -1.4 | 65.9% | 79.4% | 13.5 | 2.0 | 30.4 |
| seqnet_v1 | 30-60 | 399493 | 14203 | 8.4 | 4.8 | 19.1 | -1.8 | 51.5% | 79.7% | 21.0 | 2.8 | 42.1 |
| seqnet_v1 | 60-90 | 291000 | 10897 | 11.3 | 6.9 | 25.4 | -2.3 | 39.1% | 79.8% | 29.0 | 3.7 | 55.8 |
| seqnet_v1 | 90-180 | 462865 | 9246 | 13.9 | 8.6 | 31.1 | -2.9 | 32.2% | 79.5% | 35.2 | 4.6 | 68.3 |
| seqnet_v2 | 0-15 | 489764 | 14827 | 4.1 | 2.0 | 9.5 | -1.4 | 78.0% | 79.3% | 8.8 | 1.4 | 21.8 |
| seqnet_v2 | 15-30 | 250367 | 14237 | 5.8 | 3.1 | 13.4 | -1.8 | 66.4% | 79.4% | 13.3 | 2.0 | 30.2 |
| seqnet_v2 | 30-60 | 399493 | 14203 | 8.3 | 4.7 | 19.0 | -2.3 | 51.9% | 79.8% | 20.7 | 2.8 | 41.8 |
| seqnet_v2 | 60-90 | 291000 | 10897 | 11.3 | 6.8 | 25.2 | -3.1 | 39.4% | 79.8% | 28.5 | 3.7 | 55.6 |
| seqnet_v2 | 90-180 | 462865 | 9246 | 13.9 | 8.5 | 31.2 | -4.3 | 32.6% | 79.2% | 34.2 | 4.6 | 68.3 |

## seqnet_v2 vs lgbm_q champion (paired, bootstrap by day)

| base | model | horizon_bucket | n | n_days | mae_base | mae_model | delta | pct | ci_lo | ci_hi |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| lgbm_q | seqnet_v2 | 0-15 | 489764 | 10 | 4.2 | 4.1 | -0.0 | -0.9% | -0.0 | -0.0 |
| lgbm_q | seqnet_v2 | 15-30 | 250367 | 10 | 5.9 | 5.8 | -0.1 | -1.4% | -0.1 | -0.1 |
| lgbm_q | seqnet_v2 | 30-60 | 399493 | 10 | 8.5 | 8.3 | -0.1 | -1.6% | -0.2 | -0.1 |
| lgbm_q | seqnet_v2 | 60-90 | 291000 | 10 | 11.4 | 11.3 | -0.1 | -1.3% | -0.2 | -0.1 |
| lgbm_q | seqnet_v2 | 90-180 | 462865 | 10 | 14.0 | 13.9 | -0.1 | -0.7% | -0.2 | -0.0 |

## seqnet_v2 window coverage (nominal 80%)

| horizon_bucket | n | nominal | empirical | width_median |
|---|---:|---:|---:|---:|
| 0-15 | 489764 | 80.0% | 79.3% | 8.8 |
| 15-30 | 250367 | 80.0% | 79.4% | 13.3 |
| 30-60 | 399493 | 80.0% | 79.8% | 20.7 |
| 60-90 | 291000 | 80.0% | 79.8% | 28.5 |
| 90-180 | 462865 | 80.0% | 79.2% | 34.2 |

## seqnet_v2 coverage by freshness

| freshness | n | nominal | empirical | width_median |
|---|---:|---:|---:|---:|
| AGING | 473933 | 80.0% | 79.6% | 21.3 |
| FRESH | 1182485 | 80.0% | 79.4% | 21.1 |
| STALE | 237071 | 80.0% | 79.8% | 21.4 |

## By evidence freshness (test)

| model | freshness | n | n_runs | mae | median_ae | p90_ae | bias | within5 | coverage | width_median | pinball | interval_score |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| carry_forward | AGING | 473933 | 14141 | 14.0 | 8.0 | 34.0 | -5.4 | 41.0% | 5.4% | 0.0 | 7.0 | 139.8 |
| carry_forward | FRESH | 1182485 | 15223 | 14.0 | 8.0 | 34.0 | -5.3 | 41.1% | 5.4% | 0.0 | 7.0 | 139.7 |
| carry_forward | STALE | 237071 | 12495 | 14.1 | 8.0 | 34.0 | -5.3 | 41.1% | 5.4% | 0.0 | 7.0 | 140.6 |
| lgbm_q | AGING | 473933 | 14141 | 8.8 | 4.4 | 21.1 | -1.9 | 53.4% | 79.9% | 22.4 | 2.9 | 44.0 |
| lgbm_q | FRESH | 1182485 | 15223 | 8.8 | 4.4 | 21.1 | -1.9 | 53.4% | 79.6% | 22.3 | 2.9 | 44.0 |
| lgbm_q | STALE | 237071 | 12495 | 8.9 | 4.5 | 21.3 | -2.0 | 53.2% | 79.8% | 22.4 | 3.0 | 45.0 |
| seqnet_v1 | AGING | 473933 | 14141 | 8.7 | 4.5 | 20.7 | -1.8 | 53.4% | 79.7% | 21.7 | 2.9 | 43.7 |
| seqnet_v1 | FRESH | 1182485 | 15223 | 8.7 | 4.4 | 20.8 | -1.9 | 53.5% | 79.4% | 21.5 | 2.9 | 43.8 |
| seqnet_v1 | STALE | 237071 | 12495 | 8.9 | 4.5 | 21.1 | -2.0 | 53.2% | 79.7% | 21.8 | 3.0 | 44.8 |
| seqnet_v2 | AGING | 473933 | 14141 | 8.7 | 4.4 | 20.7 | -2.6 | 53.9% | 79.6% | 21.3 | 2.9 | 43.6 |
| seqnet_v2 | FRESH | 1182485 | 15223 | 8.7 | 4.4 | 20.8 | -2.6 | 54.0% | 79.4% | 21.1 | 2.9 | 43.6 |
| seqnet_v2 | STALE | 237071 | 12495 | 8.8 | 4.4 | 21.0 | -2.7 | 53.7% | 79.8% | 21.4 | 3.0 | 44.5 |

## Revision stats

| model | n_targets | n_revisions | median_abs_rev | mean_abs_rev | share_large |
|---|---:|---:|---:|---:|---:|
| lgbm_q | 278113 | 2218749 | 1.5 | 3.5 | 8.3% |
| seqnet_v1 | 278113 | 2218749 | 1.5 | 3.4 | 7.6% |
| seqnet_v2 | 278113 | 2218749 | 1.6 | 3.5 | 7.8% |

## seqnet_v2 raw vs calibrated (test)

| model | group | n | n_runs | mae | median_ae | p90_ae | bias | within5 | coverage | width_median | pinball | interval_score |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| seqnet_v2_raw | all | 1893489 | 15592 | 8.7 | 4.4 | 20.8 | -2.6 | 53.9% | 78.6% | 20.3 | 2.9 | 43.8 |
| seqnet_v2 | all | 1893489 | 15592 | 8.7 | 4.4 | 20.8 | -2.6 | 53.9% | 79.5% | 21.2 | 2.9 | 43.7 |

## Training curve (pinball on r)

| epoch | train_pinball | valid_pinball | lr | seconds | gpu_peak_mb |
|---:|---:|---:|---:|---:|---:|
| 1 | 3.6 | 3.1 | 0.0 | 32.4 | 483 |
| 2 | 2.9 | 3.0 | 0.0 | 30.2 | 485 |
| 3 | 2.8 | 2.9 | 0.0 | 30.4 | 485 |
| 4 | 2.7 | 2.9 | 0.0 | 29.0 | 485 |
| 5 | 2.7 | 2.9 | 0.0 | 32.0 | 485 |
| 6 | 2.6 | 2.9 | 0.0 | 41.8 | 485 |
| 7 | 2.6 | 2.9 | 0.0 | 82.8 | 485 |
| 8 | 2.6 | 2.9 | 0.0 | 66.3 | 485 |
| 9 | 2.6 | 2.9 | 0.0 | 38.7 | 485 |
| 10 | 2.6 | 2.9 | 0.0 | 35.6 | 485 |
| 11 | 2.5 | 2.9 | 0.0 | 33.5 | 485 |
| 12 | 2.5 | 2.9 | 0.0 | 32.2 | 485 |
| 13 | 2.5 | 2.9 | 0.0 | 36.5 | 485 |
| 14 | 2.5 | 2.9 | 0.0 | 38.0 | 485 |
| 15 | 2.4 | 2.9 | 0.0 | 35.6 | 485 |
| 16 | 2.4 | 3.0 | 0.0 | 32.5 | 485 |
| 17 | 2.4 | 3.0 | 0.0 | 33.7 | 485 |
| 18 | 2.4 | 3.0 | 0.0 | 39.5 | 485 |
| 19 | 2.4 | 3.0 | 0.0 | 33.4 | 485 |
| 20 | 2.3 | 3.0 | 0.0 | 32.5 | 485 |
| 21 | 2.3 | 3.0 | 0.0 | 31.3 | 485 |
| 22 | 2.3 | 3.0 | 0.0 | 93.6 | 485 |
| 23 | 2.3 | 3.0 | 0.0 | 99.3 | 485 |
| 24 | 2.3 | 3.0 | 0.0 | 39.3 | 485 |

## C32 notes: GPU vs CPU run

| | seqnet_v1 (C13, CPU) | seqnet_v2 (C32, GPU) |
|---|---|---|
| hardware | CPU, torch 2.15.0+cpu, 8 threads | RTX 3060 Laptop 6 GB, torch 2.15.0+cu132, bf16 AMP |
| train groups | 400k (2.67M rows) | all 954,468 with labels (6.37M rows) |
| net | d=64, 2 layers, batch 1024 | d=128, 3 layers, batch 2048 |
| epochs run / best | 17 / 16 (35-min budget hit) | 24 / 8 (cosine schedule over 24 epochs) |
| epoch time | 80-340 s for 400k groups | 29-33 s for 954k groups (up to ~99 s when other agents' jobs competed for CPU) |
| fit time | 2127 s | 1069 s |
| GPU memory | - | peak 485 MB allocated / 740 MB reserved |
| best valid pinball (60k-group calib sample) | 2.873 | 2.854 |

Run 1 (epochs 60 / patience 6) stopped early at epoch 15, best epoch 9, while the LR was still high,
and only tied v1 (MAE 8.764). It is kept as `reports/seqnet_v2_run1.*` / `models/seqnet_v2_run1`.
The early-stopping sample is drawn from calib, which is also used for conformal calibration,
the same as in v1. Validation loss rises after epoch 8 (train keeps falling), so the larger model overfits
the October train period; the best-epoch weights are kept.
