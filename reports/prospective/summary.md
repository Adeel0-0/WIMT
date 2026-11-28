# Prospective evaluation — cumulative summary

- **Data source**: pjay-in/indian-railways-delays (NTES, CC BY 4.0), source=pjay_live
- **generated_at**: 2026-11-27T13:29:21+00:00
- **champion**: lgbm_q_v2
- **model_used_through**: 2026-11-23
- **features**: v=2p (v2 settings: {"sample_runs_frac": 0.2, "seed": 0, "age_max_min": 60.0, "fresh_share": 0.5, "lag_min": 2.0}; frozen hist data/lake/features/v=2/_hist)
- **evidence**: station-reported observations only; common support of all models
- **days_scored**: 1 (2026-11-24 .. 2026-11-24)

**How to read this.** Every forecast predicts the *residual* r = (actual arrival delay at the target) - (delay at the last reported event, d_last); the ETA is scheduled arrival + d_last + predicted r. *Carry-forward* is the baseline that predicts r = 0 (the train keeps its current delay). Errors are in minutes, error = q50 - r, positive = predicted too late. MAE / median / p90 are of |error|; bias is mean error; within5 is the share of forecasts within 5 minutes. *Coverage* is the share of actual residuals inside the [q10, q90] interval (nominal 80%); width is q90 - q10. Pinball is the mean quantile loss over q10/q50/q90 and the interval score is the Gneiting-Raftery score of the 80% interval (lower is better for both). In paired comparisons delta = MAE(model) - MAE(base): negative means the model is better; the 95% CI comes from resampling whole service days. All models are scored on the same rows (common support).

## Pooled over prospective days

| role | model | n | n_runs | mae | median_ae | bias | coverage | width_median | vs_cf_pct |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| baseline | carry_forward | 198497 | 1575 | 13.9 | 8.0 | -5.5 | 5.3% | 0.0 | 0.0 |
| baseline | hist_recovery | 198497 | 1575 | 12.2 | 7.0 | -2.6 | 78.5% | 32.0 | -12.4 |
| challenger | seqnet_v1 | 198497 | 1575 | 8.7 | 4.4 | -2.3 | 79.3% | 21.3 | -37.2 |
| champion | lgbm_q_v2 | 198497 | 1575 | 8.8 | 4.4 | -2.1 | 79.2% | 22.1 | -36.7 |

## Per day

| service_date | role | model | n | n_runs | mae | median_ae | bias | coverage | width_median | vs_cf_pct |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 2026-11-24 | baseline | carry_forward | 198497 | 1575 | 13.9 | 8.0 | -5.5 | 5.3% | 0.0 | 0.0 |
| 2026-11-24 | baseline | hist_recovery | 198497 | 1575 | 12.2 | 7.0 | -2.6 | 78.5% | 32.0 | -12.4 |
| 2026-11-24 | challenger | seqnet_v1 | 198497 | 1575 | 8.7 | 4.4 | -2.3 | 79.3% | 21.3 | -37.2 |
| 2026-11-24 | champion | lgbm_q_v2 | 198497 | 1575 | 8.8 | 4.4 | -2.1 | 79.2% | 22.1 | -36.7 |

## By freshness (pooled)

| freshness | role | model | n | n_runs | mae | median_ae | bias | coverage | width_median |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|
| AGING | baseline | carry_forward | 49354 | 1400 | 13.9 | 8.0 | -5.5 | 5.4% | 0.0 |
| AGING | baseline | hist_recovery | 49354 | 1400 | 12.1 | 6.0 | -3.1 | 75.7% | 28.0 |
| AGING | challenger | seqnet_v1 | 49354 | 1400 | 8.7 | 4.4 | -2.1 | 79.7% | 21.3 |
| AGING | champion | lgbm_q_v2 | 49354 | 1400 | 8.8 | 4.4 | -2.0 | 79.4% | 22.2 |
| FRESH | baseline | carry_forward | 124192 | 1540 | 14.0 | 8.0 | -5.6 | 5.3% | 0.0 |
| FRESH | baseline | hist_recovery | 124192 | 1540 | 12.2 | 7.0 | -2.3 | 81.2% | 35.6 |
| FRESH | challenger | seqnet_v1 | 124192 | 1540 | 8.8 | 4.4 | -2.4 | 79.1% | 21.3 |
| FRESH | champion | lgbm_q_v2 | 124192 | 1540 | 8.9 | 4.4 | -2.2 | 79.0% | 22.1 |
| STALE | baseline | carry_forward | 24951 | 1276 | 13.6 | 8.0 | -5.1 | 5.2% | 0.0 |
| STALE | baseline | hist_recovery | 24951 | 1276 | 12.2 | 7.0 | -3.3 | 70.5% | 23.0 |
| STALE | challenger | seqnet_v1 | 24951 | 1276 | 8.5 | 4.3 | -2.2 | 79.6% | 21.0 |
| STALE | champion | lgbm_q_v2 | 24951 | 1276 | 8.5 | 4.3 | -2.0 | 79.9% | 21.8 |

## By horizon (pooled)

| horizon_bucket | role | model | n | n_runs | mae | median_ae | bias | coverage | width_median |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|
| 0-15 | baseline | carry_forward | 50937 | 1503 | 6.1 | 3.0 | -3.6 | 11.0% | 0.0 |
| 0-15 | baseline | hist_recovery | 50937 | 1503 | 5.4 | 3.0 | -1.9 | 80.9% | 13.9 |
| 0-15 | challenger | seqnet_v1 | 50937 | 1503 | 4.2 | 2.0 | -1.3 | 79.1% | 8.7 |
| 0-15 | champion | lgbm_q_v2 | 50937 | 1503 | 4.2 | 1.9 | -1.2 | 79.4% | 8.6 |
| 15-30 | baseline | carry_forward | 26100 | 1434 | 9.1 | 5.0 | -4.7 | 6.0% | 0.0 |
| 15-30 | baseline | hist_recovery | 26100 | 1434 | 7.9 | 4.0 | -2.2 | 78.4% | 21.0 |
| 15-30 | challenger | seqnet_v1 | 26100 | 1434 | 5.9 | 3.1 | -1.7 | 79.4% | 13.5 |
| 15-30 | champion | lgbm_q_v2 | 26100 | 1434 | 5.9 | 3.1 | -1.6 | 79.1% | 13.6 |
| 30-60 | baseline | carry_forward | 41895 | 1452 | 13.6 | 9.0 | -6.4 | 3.8% | 0.0 |
| 30-60 | baseline | hist_recovery | 41895 | 1452 | 11.7 | 7.0 | -2.6 | 77.8% | 32.8 |
| 30-60 | challenger | seqnet_v1 | 41895 | 1452 | 8.6 | 4.8 | -2.4 | 79.5% | 20.8 |
| 30-60 | champion | lgbm_q_v2 | 41895 | 1452 | 8.7 | 4.8 | -2.2 | 79.1% | 21.3 |
| 60-90 | baseline | carry_forward | 30633 | 1065 | 18.7 | 12.0 | -7.9 | 2.6% | 0.0 |
| 60-90 | baseline | hist_recovery | 30633 | 1065 | 16.0 | 11.0 | -3.2 | 77.6% | 44.3 |
| 60-90 | challenger | seqnet_v1 | 30633 | 1065 | 11.4 | 6.9 | -3.0 | 79.4% | 28.7 |
| 60-90 | champion | lgbm_q_v2 | 30633 | 1065 | 11.6 | 6.9 | -2.7 | 79.1% | 29.0 |
| 90-180 | baseline | carry_forward | 48932 | 917 | 21.8 | 15.0 | -5.7 | 2.0% | 0.0 |
| 90-180 | baseline | hist_recovery | 48932 | 917 | 19.5 | 13.5 | -3.2 | 77.2% | 54.6 |
| 90-180 | challenger | seqnet_v1 | 48932 | 917 | 13.5 | 8.4 | -3.0 | 79.2% | 34.5 |
| 90-180 | champion | lgbm_q_v2 | 48932 | 917 | 13.6 | 8.4 | -2.9 | 79.3% | 34.7 |

## Paired MAE (day-bootstrap CI; needs >= 2 days)

| group | base | model | n | n_days | mae_base | mae_model | delta | pct | ci_lo | ci_hi |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| all | carry_forward | lgbm_q_v2 | 198497 | 1 | 13.9 | 8.8 | -5.1 | -36.7% | n/a | n/a |
| all | carry_forward | seqnet_v1 | 198497 | 1 | 13.9 | 8.7 | -5.2 | -37.2% | n/a | n/a |
| all | lgbm_q_v2 | seqnet_v1 | 198497 | 1 | 8.8 | 8.7 | -0.1 | -0.8% | n/a | n/a |

## Champion vs carry-forward by horizon

| horizon_bucket | base | model | n | n_days | mae_base | mae_model | delta | pct | ci_lo | ci_hi |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 0-15 | carry_forward | lgbm_q_v2 | 50937 | 1 | 6.1 | 4.2 | -2.0 | -32.2% | n/a | n/a |
| 15-30 | carry_forward | lgbm_q_v2 | 26100 | 1 | 9.1 | 5.9 | -3.2 | -35.0% | n/a | n/a |
| 30-60 | carry_forward | lgbm_q_v2 | 41895 | 1 | 13.6 | 8.7 | -4.9 | -36.3% | n/a | n/a |
| 60-90 | carry_forward | lgbm_q_v2 | 30633 | 1 | 18.7 | 11.6 | -7.2 | -38.3% | n/a | n/a |
| 90-180 | carry_forward | lgbm_q_v2 | 48932 | 1 | 21.8 | 13.6 | -8.3 | -37.9% | n/a | n/a |
