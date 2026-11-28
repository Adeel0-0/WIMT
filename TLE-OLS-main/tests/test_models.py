"""Tests for tle/models on synthetic frames following contract.EXAMPLE_SCHEMA."""
from __future__ import annotations

import math

import numpy as np
import polars as pl
import pytest

from tle.features.contract import EXAMPLE_SCHEMA, PRED_SCHEMA, conform_examples, horizon_bucket_expr
from tle.models.baselines import HistoricalRecovery, carry_forward, schedule_baseline
from tle.models.calibrate import ConformalCalibrator, conformal_quantile
from tle.models.lgbm_q import LgbmQuantile
from tle.models.order import monotone
from tle.models.registry import load_model_card, save_model_card

CATS = ["MEX", "SF", "PASS", "RAJ"]
CAT_EFFECT = {"MEX": 0.0, "SF": -3.0, "PASS": 4.0, "RAJ": -6.0}


def make_examples(n: int, seed: int = 0, n_trains: int = 40, k: int = 6,
                  cats: list[str] | None = None) -> pl.DataFrame:
    """Synthetic example table: r learnable from d_last, horizon, hist_delta_med, category."""
    cats = cats or CATS
    rng = np.random.default_rng(seed)
    g = max(n // k, 1)
    n = g * k
    train_idx = rng.integers(0, n_trains, g)
    issue_seq = rng.integers(1, 20, g)
    day = rng.integers(0, 30, g)
    issue_ms = (np.datetime64("2026-01-01T00:00:00", "ms").astype(np.int64)
                + day * 86_400_000 + rng.integers(0, 86_400_000, g))
    d_last_g = np.maximum(rng.normal(15, 25, g), -5).astype(np.float32)
    cat_g = rng.integers(0, len(cats), g)
    ev_g = rng.integers(0, 2, g)
    run_g = train_idx * 1000 + day

    rep = lambda a: np.repeat(a, k)  # noqa: E731
    sa = np.tile(np.arange(1, k + 1), g)
    tr_i, iseq, d_last = rep(train_idx), rep(issue_seq), rep(d_last_g)
    tseq = iseq + sa
    horizon = (11.0 * sa + rng.normal(0, 3, n)).clip(1, None).astype(np.float32)
    hist_delta = (((tr_i * 31 + tseq * 17) % 21) - 10).astype(np.float32) * 0.8
    cat_i = rep(cat_g)
    cat_names = np.array(cats, dtype=object)[cat_i]
    cat_eff = np.array([CAT_EFFECT.get(c, 0.0) for c in cats])[cat_i]
    noise = rng.gamma(2.0, 1.0 + horizon / 30.0) - 2.0 * (1.0 + horizon / 30.0)
    r = (-0.4 * d_last * horizon / (horizon + 60.0) + 0.8 * hist_delta + cat_eff
         + 0.03 * horizon + noise).astype(np.float32)
    eligible = rng.random(n) > 0.05
    r_out = np.where(eligible, r, np.nan).astype(np.float32)
    issue_at = rep(issue_ms)
    sched = issue_at + ((horizon - d_last) * 60_000).astype(np.int64)
    trains = np.array([f"{12000 + i}" for i in range(n_trains)], dtype=object)
    stations = np.array([f"ST{i:03d}" for i in range(400)], dtype=object)

    df = pl.DataFrame({
        "run_id": pl.Series(rep(run_g)).cast(pl.Utf8),
        "service_date": (rep(day) + 20454).astype(np.int32),
        "train_no": trains[tr_i],
        "issue_seq": iseq,
        "issue_station": stations[(tr_i * 7 + iseq) % 400],
        "issue_event": np.array(["ARR", "DEP"], dtype=object)[rep(ev_g)],
        "issue_at": issue_at,
        "target_seq": tseq,
        "target_station": stations[(tr_i * 7 + tseq) % 400],
        "sched_target_arr": sched,
        "d_last": d_last,
        "d_prev": d_last - rng.normal(0, 3, n).astype(np.float32),
        "horizon_min": horizon,
        "sched_gap_min": horizon,
        "stops_ahead": sa,
        "stops_total": np.full(n, 40),
        "progress": (iseq / 40.0).astype(np.float32),
        "n_reported_so_far": iseq,
        "hour_ist": ((issue_at // 3_600_000) % 24).astype(np.int8),
        "weekday": (rep(day) % 7).astype(np.int8),
        "target_day_offset": np.zeros(n, dtype=np.int8),
        "hist_target_delay_med": hist_delta + 10,
        "hist_issue_delay_med": np.full(n, 10.0, dtype=np.float32),
        "hist_delta_med": hist_delta,
        "hist_station_delay_med": np.full(n, 8.0, dtype=np.float32),
        "hist_n": np.full(n, 50, dtype=np.int32),
        "category": cat_names,
        "r": r_out,
        "label_eligible": eligible,
        "split": np.full(n, "train", dtype=object),
    }, nan_to_null=True)
    df = df.with_columns(
        pl.col("service_date").cast(pl.Date),
        pl.col("issue_at").cast(pl.Datetime("ms", "UTC")),
        pl.col("sched_target_arr").cast(pl.Datetime("ms", "UTC")),
        (pl.col("d_last") - pl.col("d_prev")).alias("d_trend"),
        pl.when(pl.col("issue_event") == "DEP").then(pl.lit(1.0)).otherwise(None).alias("dwell_over_min"),
        (pl.col("r") + pl.col("d_last")).alias("y_arr_delay"),
        pl.lit(2.0).alias("evidence_age_min"),
        pl.lit("FRESH").alias("freshness"),
    )
    return conform_examples(df)


@pytest.fixture(scope="module")
def data():
    return make_examples(24_000, seed=1), make_examples(6_000, seed=2), make_examples(12_000, seed=3)


@pytest.fixture(scope="module")
def lgbm(data):
    tr, va, _ = data
    return LgbmQuantile(n_estimators=120, learning_rate=0.1, num_leaves=31, min_data_in_leaf=50).fit(tr, va)


def _check_pred(pred: pl.DataFrame, n: int):
    assert pred.schema == pl.Schema(PRED_SCHEMA)
    assert pred.height == n


def _mae(ex, pred):
    m = ex.get_column("label_eligible").to_numpy()
    r = ex.get_column("r").to_numpy()[m]
    return float(np.mean(np.abs(r - pred.get_column("q50").to_numpy()[m])))


# ------------------------------------------------------------------ baselines
def test_generator_schema():
    ex = make_examples(600)
    assert list(ex.schema) == list(EXAMPLE_SCHEMA)


def test_schedule_and_carry_forward():
    ex = make_examples(600)
    s, c = schedule_baseline(ex), carry_forward(ex)
    _check_pred(s, ex.height)
    _check_pred(c, ex.height)
    d = ex.get_column("d_last").to_numpy()
    for q in PRED_SCHEMA:
        np.testing.assert_allclose(s.get_column(q).to_numpy(), -d)
        assert (c.get_column(q).to_numpy() == 0).all()


def _hand_ex(rows):
    base = make_examples(len(rows) * 6).head(len(rows))
    upd = pl.DataFrame(rows, schema={"train_no": pl.Utf8, "issue_station": pl.Utf8, "target_station": pl.Utf8,
                                     "horizon_min": pl.Float32, "r": pl.Float32}, orient="row")
    return base.with_columns([upd.get_column(c) for c in upd.columns]).with_columns(
        pl.lit(True).alias("label_eligible"))


def test_historical_recovery_exact_and_backoff(tmp_path):
    rows = []
    # Level 0 group: 5 rows A/X/Y r = 0..4 (min_n=5 -> used)
    rows += [("A", "X", "Y", 20.0, float(v)) for v in range(5)]
    # Same target Y, bucket 15-30 but other train/issue: 3 rows -> level0 groups too small
    rows += [("B", "X", "Y", 20.0, 10.0), ("C", "X", "Y", 20.0, 20.0), ("D", "X", "Y", 20.0, 30.0)]
    # Bucket 60-90 rows at many stations (level 2 group)
    rows += [("E", "X", f"Z{i}", 70.0, float(100 + i)) for i in range(6)]
    ex = _hand_ex(rows)
    m = HistoricalRecovery(min_n=5).fit(ex)
    q = lambda a, p: float(np.percentile(np.asarray(a, dtype=np.float64), p))  # noqa: E731
    test = _hand_ex([
        ("A", "X", "Y", 20.0, 0.0),     # level 0
        ("Q", "W", "Y", 25.0, 0.0),     # level 1: (Y, 15-30) has 8 rows
        ("Q", "W", "Z9", 75.0, 0.0),    # level 2: bucket 60-90 has 6 rows
        ("Q", "W", "Z9", 5.0, 0.0),     # global
    ])
    p = m.predict(test)
    _check_pred(p, 4)
    lvl1 = [0, 1, 2, 3, 4, 10, 20, 30]
    lvl2 = [100 + i for i in range(6)]
    glob = lvl1 + lvl2
    for qc, pp in (("q10", 10), ("q50", 50), ("q90", 90)):
        got = p.get_column(qc).to_numpy()
        exp = [q(range(5), pp), q(lvl1, pp), q(lvl2, pp), q(glob, pp)]
        np.testing.assert_allclose(got, exp, rtol=1e-6)
    m2 = HistoricalRecovery.load(m.save(tmp_path / "hr"))
    assert m2.predict(test).equals(p)


def test_historical_recovery_ignores_ineligible():
    ex = make_examples(1200, seed=5)
    bad = ex.with_columns(pl.when(~pl.col("label_eligible")).then(pl.lit(1e6)).otherwise(pl.col("r")).alias("r"))
    p1 = HistoricalRecovery(min_n=5).fit(ex).predict(ex)
    p2 = HistoricalRecovery(min_n=5).fit(bad).predict(ex)
    assert p1.equals(p2)


# ------------------------------------------------------------------ lightgbm
def test_lgbm_beats_carry_forward(data, lgbm):
    _, _, te = data
    p = lgbm.predict(te)
    _check_pred(p, te.height)
    mae_m, mae_cf = _mae(te, p), _mae(te, carry_forward(te))
    mae_hr = _mae(te, HistoricalRecovery().fit(data[0]).predict(te))
    assert mae_m < 0.8 * mae_cf, (mae_m, mae_cf)
    assert mae_m < mae_hr, (mae_m, mae_hr)


def test_lgbm_quantiles_never_cross(data, lgbm):
    p = lgbm.predict(data[2]).to_numpy()
    assert np.isfinite(p).all()
    assert (p[:, 0] <= p[:, 1]).all() and (p[:, 1] <= p[:, 2]).all()
    cov = np.mean((data[2]["r"].to_numpy() >= p[:, 0]) & (data[2]["r"].to_numpy() <= p[:, 2]))
    assert 0.6 < cov < 0.95


def test_lgbm_categorical_unknowns(data, lgbm):
    te = data[2].head(500)
    unk = te.with_columns(pl.lit("NEWCAT").alias("category"), pl.lit("XYZ").alias("issue_event"))
    nul = te.with_columns(pl.lit(None, dtype=pl.Utf8).alias("category"))
    for frame in (unk, nul):
        p = lgbm.predict(frame)
        _check_pred(p, 500)
        assert np.isfinite(p.to_numpy()).all()
    assert set(lgbm.cat_maps["category"]) == set(CATS)


def test_lgbm_save_load_roundtrip(data, lgbm, tmp_path):
    lgbm.save(tmp_path / "m")
    m2 = LgbmQuantile.load(tmp_path / "m")
    a, b = lgbm.predict(data[2]), m2.predict(data[2])
    assert a.equals(b)
    fi = m2.feature_importance()
    assert fi.height == len(m2.features) and fi.columns[0] == "feature"


def test_lgbm_no_valid_and_order_preserved(data):
    tr = data[0].head(3000)
    m = LgbmQuantile(n_estimators=20, min_data_in_leaf=20, num_threads=2).fit(tr)
    shuffled = tr.sample(fraction=1.0, shuffle=True, seed=3)
    p, ps = m.predict(tr), m.predict(shuffled)
    idx = shuffled.with_row_index("_j").join(tr.with_row_index("_i"), on=["run_id", "issue_at", "target_seq"])
    np.testing.assert_array_equal(ps["q50"].to_numpy()[idx["_j"].to_numpy()],
                                  p["q50"].to_numpy()[idx["_i"].to_numpy()])


# ------------------------------------------------------------------ conformal
def test_conformal_quantile_finite_sample():
    s = np.arange(1, 11, dtype=float)        # n=10, alpha=0.2 -> k=ceil(11*0.8)=9
    assert conformal_quantile(s, 0.2) == 9.0
    assert conformal_quantile(np.arange(3.0), 0.01) == 2.0   # k > n -> max


def test_conformal_fixes_narrow_predictor(data, tmp_path):
    _, cal, _ = data
    cal = pl.concat([cal, make_examples(12_000, seed=7)])
    hold = make_examples(20_000, seed=11)

    def narrow(ex):  # correct median-ish, band far too narrow
        m = (-0.4 * pl.col("d_last") * pl.col("horizon_min") / (pl.col("horizon_min") + 60)
             + 0.8 * pl.col("hist_delta_med") + 0.03 * pl.col("horizon_min"))
        return ex.select((m - 0.5).cast(pl.Float32).alias("q10"), m.cast(pl.Float32).alias("q50"),
                         (m + 0.5).cast(pl.Float32).alias("q90"))

    def coverage(ex, p):
        msk = ex["label_eligible"].to_numpy()
        r = ex["r"].to_numpy()[msk]
        return float(np.mean((r >= p["q10"].to_numpy()[msk]) & (r <= p["q90"].to_numpy()[msk])))

    assert coverage(hold, narrow(hold)) < 0.4
    c = ConformalCalibrator(alpha=0.2).fit(cal, narrow(cal))
    w = c.widen(hold, narrow(hold))
    _check_pred(w, hold.height)
    cov = coverage(hold, w)
    assert 0.75 <= cov <= 0.85, cov
    assert w["q50"].equals(narrow(hold)["q50"])
    a = w.to_numpy()
    assert (a[:, 0] <= a[:, 1]).all() and (a[:, 1] <= a[:, 2]).all()
    # per-bucket coverage also close (strata calibrated separately)
    hb = hold.select(horizon_bucket_expr())["horizon_bucket"]
    for b in hb.unique().to_list():
        sel = (hb == b).to_numpy()
        if sel.sum() > 2000:
            assert 0.72 <= coverage(hold.filter(sel), w.filter(sel)) <= 0.88
    c2 = ConformalCalibrator.load(c.save(tmp_path / "cal"))
    assert c2.widen(hold, narrow(hold)).equals(w)


def test_conformal_extra_stratum_and_pooled_fallback():
    ex = make_examples(3000, seed=4).with_columns(
        pl.when(pl.col("stops_ahead") <= 3).then(pl.lit("fresh")).otherwise(pl.lit("stale")).alias("freshness"))
    pred = carry_forward(ex)
    c = ConformalCalibrator(alpha=0.2, strata=("horizon_bucket", "freshness"), min_n=200).fit(ex, pred)
    assert c.used_strata == ["horizon_bucket", "freshness"]
    assert len(c.q_hat) >= 1 and any(n < 200 for n in c.n.values()) or len(c.q_hat) == len(c.n)
    # unseen stratum -> pooled
    other = ex.head(10).with_columns(pl.lit("never").alias("freshness"))
    np.testing.assert_allclose(c.q_hat_for(other), c.pooled_q_hat)
    # missing optional column -> it is ignored at fit
    c3 = ConformalCalibrator(strata=("horizon_bucket", "freshness")).fit(ex.drop("freshness"), pred)
    assert c3.used_strata == ["horizon_bucket"]


# ------------------------------------------------------------------ ordering
def _eta(ex, p, q):
    return (ex["sched_target_arr"].dt.epoch("ms").cast(pl.Float64) / 60000.0
            + ex["d_last"].cast(pl.Float64) + p[q].cast(pl.Float64))


def test_monotone_holds_and_idempotent(data, lgbm):
    te = data[2].sample(fraction=1.0, shuffle=True, seed=9)   # rows not grouped/sorted
    p = lgbm.predict(te)
    # inject violations: big drop in the later stops
    p = p.with_columns([(pl.col(q) - pl.when(te["stops_ahead"] >= 5).then(40.0).otherwise(0.0)).cast(pl.Float32)
                        .alias(q) for q in PRED_SCHEMA])
    m = monotone(te, p)
    _check_pred(m, te.height)
    keys = ["run_id", "issue_seq", "issue_event", "issue_at"]
    for q in PRED_SCHEMA:
        chk = te.select(keys + ["target_seq"]).with_columns(_eta(te, m, q).alias("eta")) \
            .sort(keys + ["target_seq"]).with_columns(pl.col("eta").diff().over(keys).alias("d"))
        assert chk["d"].drop_nulls().min() >= -1e-3
        assert (m[q].to_numpy() >= p[q].to_numpy() - 1e-4).all()    # only ever raised
    a = m.to_numpy()
    assert (a[:, 0] <= a[:, 1]).all() and (a[:, 1] <= a[:, 2]).all()
    m2 = monotone(te, m)
    np.testing.assert_allclose(m2.to_numpy(), a, atol=1e-3)
    # already-monotone groups untouched
    single = te.filter(pl.col("stops_ahead") == 1)
    ps = p.filter(te["stops_ahead"] == 1)
    assert monotone(single, ps).equals(ps.select(list(PRED_SCHEMA)))


def test_monotone_small_exact():
    ex = make_examples(6, seed=0)   # one group, target_seq increasing, k=6
    base = (ex["sched_target_arr"].dt.epoch("ms") / 60000.0 + ex["d_last"].cast(pl.Float64)).to_numpy()
    eta_target = np.array([10, 30, 20, 25, 50, 40], dtype=float) + base[0]
    q = (eta_target - base).astype(np.float32)
    p = pl.DataFrame({"q10": q - 1, "q50": q, "q90": q + 1}, schema=PRED_SCHEMA)
    m = monotone(ex, p)
    got = m["q50"].to_numpy().astype(float) + base - base[0]
    np.testing.assert_allclose(got, [10, 30, 30, 30, 50, 50], atol=1e-3)


# ------------------------------------------------------------------ registry
def test_model_card_roundtrip(tmp_path):
    import datetime as dt
    card = {"version": "lgbm_quantile/1", "data_versions": {"lake": "abc"}, "features": ["d_last"],
            "splits": {"train": (dt.date(2026, 1, 1), dt.date(2026, 2, 1))}, "metrics": {"mae": np.float32(3.5)}}
    save_model_card(tmp_path, card)
    back = load_model_card(tmp_path)
    assert back["version"] == "lgbm_quantile/1" and back["splits"]["train"] == ["2026-01-01", "2026-02-01"]
    assert math.isclose(back["metrics"]["mae"], 3.5)
    with pytest.raises(ValueError):
        save_model_card(tmp_path, {"features": []})
