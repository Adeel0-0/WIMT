from __future__ import annotations

import json
import math
from datetime import date, datetime, timedelta, timezone

import numpy as np
import polars as pl
import pytest

from tle.eval.metrics import (common_support, coverage_table, paired_improvement,
                              revision_stats, score)
from tle.eval.report import render_report, to_json, write_report


def _ex(r, run_id=None, horizon=None, eligible=None, days=None, issue_event=None):
    n = len(r)
    return pl.DataFrame({
        "run_id": run_id or ["A"] * n,
        "service_date": days or [date(2026, 1, 1)] * n,
        "issue_event": issue_event or ["ARR"] * n,
        "issue_at": [datetime(2026, 1, 1, 8, tzinfo=timezone.utc) + timedelta(minutes=i)
                     for i in range(n)],
        "target_seq": [5] * n,
        "d_last": [0.0] * n,
        "horizon_min": horizon or [10.0] * n,
        "r": pl.Series(r, dtype=pl.Float32),
        "label_eligible": eligible or [True] * n,
    })


def _pred(q50, half=2.0):
    q = pl.Series(q50, dtype=pl.Float64)
    return pl.DataFrame({"q10": q - half, "q50": q, "q90": q + half}).cast(pl.Float32)


def test_hand_computed_metrics():
    ex = _ex([0, 10, -5, 2])
    t = score(ex, {"m": _pred([1, 6, -5, 2])}, by=())
    row = t.row(0, named=True)
    assert row["group"] == "all" and row["n"] == 4
    assert row["mae"] == pytest.approx(1.25)
    assert row["median_ae"] == pytest.approx(0.5)
    assert row["bias"] == pytest.approx(-0.75)
    assert row["within5"] == pytest.approx(1.0)
    assert row["coverage"] == pytest.approx(0.75)
    assert row["width_median"] == pytest.approx(4.0)
    assert row["pinball"] == pytest.approx(6.1 / 12)
    assert row["interval_score"] == pytest.approx(9.0)


def test_point_model_and_horizon_bucket_added():
    ex = _ex([0, 1, 2, 3], horizon=[5.0, 20.0, 20.0, 100.0])
    cf = pl.DataFrame({"q10": [0.0] * 4, "q50": [0.0] * 4, "q90": [0.0] * 4})
    t = score(ex, {"carry_forward": cf})
    assert t["horizon_bucket"].to_list() == ["0-15", "15-30", "90-180"]
    assert t.filter(pl.col("horizon_bucket") == "15-30")["mae"].item() == pytest.approx(1.5)
    assert (t["width_median"] == 0).all()
    assert t.filter(pl.col("horizon_bucket") == "0-15")["coverage"].item() == 1.0
    # q50-only frame works too (q10/q90 default to q50)
    t2 = score(ex, {"p": pl.DataFrame({"q50": [0.0] * 4})})
    assert t2["mae"].to_list() == t["mae"].to_list()


def test_multi_column_groups():
    ex = _ex([1, 2, 3, 4], issue_event=["ARR", "DEP", "ARR", "DEP"])
    t = score(ex, {"m": _pred([0, 0, 0, 0])}, by=("horizon_bucket", "issue_event"))
    assert t.height == 2
    assert dict(zip(t["issue_event"], t["mae"])) == {"ARR": 2.0, "DEP": 3.0}


def test_common_support_drops_null_and_ineligible():
    ex = _ex([0, 1, 2, 3, None], eligible=[True, True, True, False, True])
    a = _pred([0, 0, 0, 0, 0])
    b = pl.DataFrame({"q10": [0.0, None, 0.0, 0.0, 0.0], "q50": [0.0, None, 0.0, 0.0, 0.0],
                      "q90": [0.0, None, 0.0, 0.0, 0.0]})
    t, sup = score(ex, {"a": a, "b": b}, by=(), return_support=True)
    assert t["n"].to_list() == [2, 2]          # rows 0 and 2 only
    assert t["mae"].to_list() == [1.0, 1.0]
    s = {r["model"]: r for r in sup.iter_rows(named=True)}
    assert s["a"]["n_eligible"] == 3 and s["a"]["n_used"] == 2 and s["a"]["n_dropped"] == 1
    assert s["a"]["n_missing_own"] == 0 and s["b"]["n_missing_own"] == 1
    long, _ = common_support(ex, {"a": a, "b": b})
    assert long.height == 4


def test_row_count_mismatch_raises():
    with pytest.raises(ValueError):
        score(_ex([0, 1]), {"m": _pred([0])})


def test_unit_run_differs_from_forecast():
    # run A: 3 perfect forecasts; run B: 1 forecast 4 min off
    ex = _ex([0, 0, 0, 4], run_id=["A", "A", "A", "B"])
    p = {"m": _pred([0, 0, 0, 0])}
    f = score(ex, p, by=(), unit="forecast").row(0, named=True)
    r = score(ex, p, by=(), unit="run").row(0, named=True)
    assert f["mae"] == pytest.approx(1.0)
    assert r["mae"] == pytest.approx(2.0)
    assert r["n"] == 4 and r["n_runs"] == 2
    assert r["within5"] == pytest.approx(1.0)
    with pytest.raises(ValueError):
        score(ex, p, unit="day")


def _synthetic(n_days=30, per_day=60, seed=1):
    rng = np.random.default_rng(seed)
    days, runs, r, model = [], [], [], []
    for d in range(n_days):
        day_shift = rng.normal(0, 2)              # day-level effect -> clustering matters
        for i in range(per_day):
            rr = rng.normal(day_shift, 5)
            days.append(date(2026, 1, 1) + timedelta(days=d))
            runs.append(f"R{d}_{i % 6}")
            r.append(rr)
            model.append(rr + rng.normal(0, 2))
    ex = _ex(r, run_id=runs, days=days, horizon=[40.0] * len(r))
    preds = {"carry_forward": pl.DataFrame({"q50": [0.0] * len(r)}),
             "gbm": pl.DataFrame({"q50": model})}
    return ex, preds


def test_bootstrap_ci_contains_truth_and_is_reproducible():
    ex, preds = _synthetic()
    out = paired_improvement(ex, preds, model="gbm", n_boot=500, seed=7)
    row = out.row(0, named=True)
    assert row["horizon_bucket"] == "30-60" and row["n_days"] == 30
    assert row["delta"] == pytest.approx(row["mae_model"] - row["mae_base"])
    assert row["pct"] == pytest.approx(100 * row["delta"] / row["mae_base"])
    # Population truth: E|N(0,2)| - E|N(mu_d,5)| with mu_d ~ N(0,2)  => |N(0, sqrt(29))|
    true_delta = (2 - math.sqrt(29)) * math.sqrt(2 / math.pi)
    assert row["ci_lo"] < true_delta < row["ci_hi"]
    assert row["ci_lo"] < row["delta"] < row["ci_hi"]
    again = paired_improvement(ex, preds, model="gbm", n_boot=500, seed=7)
    assert again.equals(out)
    other = paired_improvement(ex, preds, model="gbm", n_boot=500, seed=8)
    assert other["ci_lo"].item() != out["ci_lo"].item()
    allg = paired_improvement(ex, preds, model="gbm", by=(), n_boot=50)
    assert allg["group"].to_list() == ["all"]


def test_coverage_table():
    ex = _ex([0, 10, -5, 2])
    t = coverage_table(ex, _pred([1, 6, -5, 2]), by=())
    assert t.columns == ["group", "n", "nominal", "empirical", "width_median"]
    assert t.row(0) == ("all", 4, 0.8, 0.75, 4.0)


def test_revision_stats():
    ex = _ex([0, 0, 0, 0])
    ex = ex.with_columns(pl.Series("d_last", [0.0, 5.0, 5.0, 5.0]))
    # eta offsets: 0, 5, 20, 21 -> revisions 5, 15, 1
    t = revision_stats(ex, pl.DataFrame({"q50": [0.0, 0.0, 15.0, 16.0]}))
    row = t.row(0, named=True)
    assert row["n_targets"] == 1 and row["n_revisions"] == 3
    assert row["median_abs_rev"] == pytest.approx(5.0)
    assert row["share_large"] == pytest.approx(1 / 3)


def test_report_renders_all_tables(tmp_path):
    ex, preds = _synthetic(n_days=5, per_day=10)
    tables = {
        "Scores by horizon": score(ex, preds),
        "GBM vs carry-forward": paired_improvement(ex, preds, model="gbm", n_boot=20),
        "Coverage": coverage_table(ex, preds["gbm"]),
        "Revisions": revision_stats(ex, preds["gbm"]),
    }
    meta = {"data_source": "synthetic", "splits": {"test": (date(2026, 1, 1), date(2026, 1, 5))},
            "rows_per_split": {"test": ex.height}, "lag": "2 min",
            "model_versions": {"gbm": "v0"}}
    text = render_report(meta, tables)
    for name in tables:
        assert f"## {name}" in text
    assert "How to read this" in text and "carry-forward" in text.lower()
    assert "2026-01-01 to 2026-01-05" in text
    assert "%" in text                     # shares rendered as percent
    p = write_report(text, tmp_path / "sub" / "report.md")
    assert p.read_text(encoding="utf-8") == text
    j = to_json(tables, tmp_path / "scores.json", meta=meta)
    data = json.loads(j.read_text(encoding="utf-8"))
    assert set(data["tables"]) == set(tables)
    assert data["tables"]["Coverage"]["rows"][0]["nominal"] == 0.8
