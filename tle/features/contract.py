"""Phase 2 contract: the forecast-example table (design §09).

One row = one forecast that *would have been issued* at `issue_at` for the arrival of one
run at one later stop. The builder (tle/features) produces it, models (tle/models) train
on it, the evaluator (tle/eval) scores it. All three agree on these columns.

Point-in-time rule: every feature uses only evidence with
    effective_available_at = occurred_at + LAG  <=  issue_at
Evidence = station-REPORTED observations only (NTES-filled estimates may be back-filled
after the fact, so they could leak the future). `run_quality` is computed over the whole
run and is therefore NEVER a feature.

Target: r = y_arr_delay - d_last   (delay change from now to the target arrival)
ETA     = sched_target_arr + d_last + r_hat   (minutes)
Carry-forward is r_hat = 0. Published schedule is r_hat = -d_last.
"""
from __future__ import annotations

from datetime import date, timedelta

import polars as pl

UTC_TS = pl.Datetime("ms", "UTC")
LAG = timedelta(minutes=2)          # assumed reporting lag for archives (stress-test 0/5/10)
MAX_HORIZON_MIN = 180               # only targets scheduled within 3 h of issue
MAX_STOPS_AHEAD = 12

# v2: forecasts are also issued on stale evidence. Per issue event, with prob FRESH_SHARE the
# age is LAG, otherwise uniform in [0, AGE_MAX_MIN]. Teaches the model (and the calibrator)
# what an old last report means. Freshness tiers follow the design's freshness ladder.
AGE_MAX_MIN = 60.0
FRESH_SHARE = 0.5
AGING_MIN, STALE_MIN = 15.0, 45.0

# C29 builder options (both default OFF so v1/v2 stay reproducible).
# disrupted=True keeps runs whose exceptions are ALL in DISRUPTED_KEEP_KINDS, using only targets
# up to the run's cut point; every other exception kind (cancelled, not_started, unknown) still
# excludes the whole run.
DISRUPTED_KEEP_KINDS = ("incomplete", "partially_cancelled", "diverted")
DISRUPTED_EXCLUDE_KINDS = ("cancelled", "not_started")


def freshness_expr(col: str = "evidence_age_min") -> pl.Expr:
    c = pl.col(col)
    return (pl.when(c <= AGING_MIN).then(pl.lit("FRESH"))
            .when(c <= STALE_MIN).then(pl.lit("AGING"))
            .otherwise(pl.lit("STALE")).alias("freshness"))

KEYS = {
    "run_id": pl.Utf8, "service_date": pl.Date, "train_no": pl.Utf8,
    "issue_seq": pl.Int16, "issue_station": pl.Utf8, "issue_event": pl.Utf8,   # ARR / DEP
    "issue_at": UTC_TS,
    "target_seq": pl.Int16, "target_station": pl.Utf8, "sched_target_arr": UTC_TS,
}

# Numeric features. Historical (hist_*) ones are fit on the TRAIN split only and joined.
NUM_FEATURES = {
    "d_last": pl.Float32,            # delay (min) of the issuing evidence event
    "evidence_age_min": pl.Float32,  # v2: issue_at - occurred_at of the issuing event (minutes)
    "d_prev": pl.Float32,            # delay at the previous reported event (null if none)
    "d_trend": pl.Float32,           # d_last - d_prev
    "dwell_over_min": pl.Float32,    # if issue_event=DEP: actual dwell - scheduled dwell at issue stop
    "horizon_min": pl.Float32,       # sched_target_arr + d_last - issue_at  (carry-forward lead)
    "sched_gap_min": pl.Float32,     # sched_target_arr - scheduled time of the issue event
    "stops_ahead": pl.Int16,         # target_seq - issue_seq
    "stops_total": pl.Int16,         # stops in the run
    "progress": pl.Float32,          # issue_seq / stops_total
    "n_reported_so_far": pl.Int16,   # reported events up to and including the issue event
    "hour_ist": pl.Int8,             # hour of issue_at in IST
    "weekday": pl.Int8,              # 0=Mon of service_date
    "target_day_offset": pl.Int8,    # IST calendar days from service_date to target sched arr
    "hist_target_delay_med": pl.Float32,  # train-period median arr delay at (train_no, target_station)
    "hist_issue_delay_med": pl.Float32,   # train-period median delay at (train_no, issue_station)
    "hist_delta_med": pl.Float32,         # hist_target - hist_issue  (typical recovery/loss)
    "hist_station_delay_med": pl.Float32, # train-period median arr delay at target_station (all trains)
    "hist_n": pl.Int32,                   # sample count behind hist_target_delay_med
}
# v3 (Phase 3): corridor / network context from OTHER trains' reported observations.
# Point-in-time: another train's observation is usable iff occurred_at + LAG <= issue_at.
# "Next stop" = this run's scheduled stop at issue_seq + 1. Null = no such evidence.
CONTEXT_FEATURES = {
    "ctx_ahead_headway_min": pl.Float32,    # min since the last other train departed issue_station toward the same next stop (≤ 120 min back)
    "ctx_ahead_delay": pl.Float32,          # that train's delay at that departure
    "ctx_ahead_trend": pl.Float32,          # that train's delay change over its last two usable reports
    "ctx_same_dir_30m": pl.Int16,           # other trains departing issue_station → next stop in last 30 min
    "ctx_opp_dir_30m": pl.Int16,            # other trains departing next stop → issue_station in last 30 min
    "ctx_issue_stn_delay_med_60m": pl.Float32,   # median delay of other trains' reports at issue_station, last 60 min
    "ctx_target_arrivals_30m": pl.Int16,    # other trains' reported arrivals at target_station, last 30 min
    "ctx_target_stn_delay_med_60m": pl.Float32,  # median delay of other trains' reports at target_station, last 60 min
    "ctx_net_delay_med_60m": pl.Float32,    # median delay of all other trains' reports network-wide, last 60 min
}
NUM_FEATURES.update(CONTEXT_FEATURES)
OWN_FEATURES_V2 = [k for k in NUM_FEATURES if k not in CONTEXT_FEATURES]  # ablation baseline

CAT_FEATURES = {
    "category": pl.Utf8,             # train category (may be null)
    "issue_event": pl.Utf8,
}
LABELS = {
    "y_arr_delay": pl.Float32,       # actual arrival delay (min) at target; null if unknown
    "r": pl.Float32,                 # y_arr_delay - d_last
    "label_eligible": pl.Boolean,
}
SPLIT = {"split": pl.Utf8}           # train / calib / test / gap
META = {"freshness": pl.Utf8}        # v2: FRESH / AGING / STALE; a calibration stratum, not a feature

EXAMPLE_SCHEMA = {**KEYS, **NUM_FEATURES, **{k: v for k, v in CAT_FEATURES.items() if k not in KEYS},
                  **LABELS, **SPLIT, **META}
FEATURES = list(NUM_FEATURES) + list(CAT_FEATURES)
FEATURES_V2 = OWN_FEATURES_V2 + list(CAT_FEATURES)   # own-train only (no ctx_*)

# Model output contract: one row per example row (same order), residual quantiles.
PRED_SCHEMA = {"q10": pl.Float32, "q50": pl.Float32, "q90": pl.Float32}

HORIZON_BUCKETS = [(-1e9, 15), (15, 30), (30, 60), (60, 90), (90, 180), (180, 1e9)]
HORIZON_LABELS = ["0-15", "15-30", "30-60", "60-90", "90-180", "180+"]


def horizon_bucket_expr(col: str = "horizon_min") -> pl.Expr:
    c = pl.col(col)
    e = pl.when(c < 15).then(pl.lit("0-15"))
    for (lo, hi), lab in zip(HORIZON_BUCKETS[1:], HORIZON_LABELS[1:]):
        e = e.when((c >= lo) & (c < hi)).then(pl.lit(lab))
    return e.otherwise(pl.lit("180+")).alias("horizon_bucket")


def default_split(service_date_min: date, service_date_max: date) -> dict[str, tuple[date, date]]:
    """Chronological split by origin date with 1-day gaps (whole runs stay together).

    Last 2 service dates are dropped: runs that start there may not have finished/published.
    Roughly 60% train / 15% calib / 25% test of the remaining days.
    """
    last = service_date_max - timedelta(days=2)
    days = (last - service_date_min).days + 1
    n_train = int(days * 0.60)
    n_cal = max(int(days * 0.15), 3)
    tr = (service_date_min, service_date_min + timedelta(days=n_train - 1))
    ca = (tr[1] + timedelta(days=2), tr[1] + timedelta(days=1 + n_cal))
    te = (ca[1] + timedelta(days=2), last)
    return {"train": tr, "calib": ca, "test": te}


def conform_examples(df: pl.DataFrame) -> pl.DataFrame:
    # Context features are optional (built only when context is requested): fill as null.
    absent_ctx = [c for c in CONTEXT_FEATURES if c not in df.columns]
    if absent_ctx:
        df = df.with_columns(pl.lit(None, dtype=CONTEXT_FEATURES[c]).alias(c) for c in absent_ctx)
    missing = [c for c in EXAMPLE_SCHEMA if c not in df.columns]
    if missing:
        raise ValueError(f"examples missing columns: {missing}")
    return df.select([pl.col(c).cast(t, strict=False) for c, t in EXAMPLE_SCHEMA.items()])
