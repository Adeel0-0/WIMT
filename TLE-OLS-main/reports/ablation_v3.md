# Rail ETA evaluation

- **comparison**: lgbm_q_v3_all (+ctx_*) vs lgbm_q_v3_own, features v3 test split

**How to read this.** Every forecast predicts the *residual* r = (actual arrival delay at the target) - (delay at the last reported event, d_last); the ETA is scheduled arrival + d_last + predicted r. *Carry-forward* is the baseline that predicts r = 0 (the train keeps its current delay). Errors are in minutes, error = q50 - r, positive = predicted too late. MAE / median / p90 are of |error|; bias is mean error; within5 is the share of forecasts within 5 minutes. *Coverage* is the share of actual residuals inside the [q10, q90] interval (nominal 80%); width is q90 - q10. Pinball is the mean quantile loss over q10/q50/q90 and the interval score is the Gneiting-Raftery score of the 80% interval (lower is better for both). In paired comparisons delta = MAE(model) - MAE(base): negative means the model is better; the 95% CI comes from resampling whole service days. All models are scored on the same rows (common support).

## Paired: +context vs own-train, by horizon_bucket

| base | model | horizon_bucket | n | n_days | mae_base | mae_model | delta | pct | ci_lo | ci_hi |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| own | all | 0-15 | 489764 | 10 | 4.2 | 4.2 | -0.0 | -0.2% | -0.0 | -0.0 |
| own | all | 15-30 | 250367 | 10 | 5.9 | 5.9 | -0.0 | -0.1% | -0.0 | -0.0 |
| own | all | 30-60 | 399493 | 10 | 8.5 | 8.5 | -0.0 | -0.1% | -0.0 | -0.0 |
| own | all | 60-90 | 291000 | 10 | 11.4 | 11.4 | -0.0 | -0.1% | -0.0 | -0.0 |
| own | all | 90-180 | 462865 | 10 | 14.0 | 14.0 | -0.0 | -0.1% | -0.0 | -0.0 |

## Paired: +context vs own-train, by ahead

| base | model | ahead | n | n_days | mae_base | mae_model | delta | pct | ci_lo | ci_hi |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| own | all | no train ahead (120m) | 1188094 | 10 | 9.6 | 9.6 | -0.0 | -0.0% | -0.0 | 0.0 |
| own | all | train ahead <=20m | 197807 | 10 | 5.7 | 5.7 | -0.0 | -0.8% | -0.1 | -0.0 |
| own | all | train ahead >20m | 507588 | 10 | 8.1 | 8.1 | -0.0 | -0.2% | -0.0 | -0.0 |

## Paired: +context vs own-train, by late

| base | model | late | n | n_days | mae_base | mae_model | delta | pct | ci_lo | ci_hi |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| own | all | d_last 15-60 | 716332 | 10 | 8.9 | 8.9 | -0.0 | -0.1% | -0.0 | -0.0 |
| own | all | d_last 60+ | 329660 | 10 | 14.7 | 14.7 | -0.0 | -0.2% | -0.1 | -0.0 |
| own | all | d_last <15 | 847497 | 10 | 6.5 | 6.5 | -0.0 | -0.1% | -0.0 | -0.0 |

## Paired: +context vs own-train, by network

| base | model | network | n | n_days | mae_base | mae_model | delta | pct | ci_lo | ci_hi |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| own | all | network median delay <30 | 1856703 | 10 | 8.8 | 8.8 | -0.0 | -0.1% | -0.0 | -0.0 |
| own | all | network median delay >=30 | 36786 | 9 | 11.5 | 11.5 | -0.0 | -0.0% | -0.0 | 0.0 |

## Paired: +context vs own-train, by freshness

| base | model | freshness | n | n_days | mae_base | mae_model | delta | pct | ci_lo | ci_hi |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| own | all | AGING | 473933 | 10 | 8.8 | 8.8 | -0.0 | -0.2% | -0.0 | -0.0 |
| own | all | FRESH | 1182485 | 10 | 8.8 | 8.8 | -0.0 | -0.1% | -0.0 | -0.0 |
| own | all | STALE | 237071 | 10 | 8.9 | 8.9 | -0.0 | -0.1% | -0.0 | 0.0 |

## Overall

| model | group | n | n_runs | mae | median_ae | p90_ae | bias | within5 | coverage | width_median | pinball | interval_score |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| own | all | 1893489 | 15592 | 8.8 | 4.4 | 21.1 | -1.9 | 53.4% | 79.7% | 22.3 | 2.9 | 44.1 |
| all | all | 1893489 | 15592 | 8.8 | 4.4 | 21.1 | -1.8 | 53.4% | 79.8% | 22.4 | 2.9 | 44.0 |
