"""Tests for tle/models/seqnet (card C13)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import polars as pl
import pytest

# torch is in the optional `seq` dependency group (CI/Docker skip it): skip, don't fail.
torch = pytest.importorskip("torch")

from tests.test_models import make_examples  # noqa: E402
from tle.features.contract import PRED_SCHEMA
from tle.models.order import GROUP_KEYS
from tle.models.seqnet import SeqNet, build_history, pack, pinball_loss, sample_groups, scatter
from tle.models.seqnet.data import fit_stats
from tle.models.seqnet.model import quantiles_from_head

FAST = dict(d=32, n_heads=2, n_layers=1, threads=4, batch_groups=128, patience=50, lr=3e-3,
            device="cpu")   # tests pin the CPU path; the GPU path has its own (skipped) test


def _shuffled(n=1200, seed=0):
    ex = make_examples(n, seed=seed)
    return ex.sample(fraction=1.0, shuffle=True, seed=seed)


def _mae(ex, pred):
    m = ex["label_eligible"].to_numpy() & ex["r"].is_not_null().to_numpy()
    return float(np.mean(np.abs(ex["r"].to_numpy()[m] - pred["q50"].to_numpy()[m])))


# ------------------------------------------------------------------ packing
def test_pack_round_trip_rows_land_in_place():
    ex = _shuffled()
    p = pack(ex, fit_stats(ex))
    assert p.n_groups == ex.select(GROUP_KEYS).unique().height
    # r scattered back equals the example r, row by row
    back = scatter(p, p.r[..., None])[:, 0]
    np.testing.assert_array_equal(np.isnan(back), ex["r"].is_null().to_numpy())
    ok = ~np.isnan(back)
    np.testing.assert_allclose(back[ok], ex["r"].to_numpy()[ok])
    # slots follow target_seq inside a group; same group <=> same keys
    df = ex.select(GROUP_KEYS + ["target_seq"]).with_columns(
        pl.Series("g", p.row_g), pl.Series("k", p.row_k))
    chk = df.group_by("g").agg(pl.struct(GROUP_KEYS).n_unique().alias("nk"),
                               (pl.col("target_seq").sort_by("k").diff().drop_nulls() > 0).all().alias("inc"),
                               (pl.col("k").sort() == pl.int_range(pl.len())).all().alias("dense"))
    assert chk["nk"].max() == 1 and chk["inc"].all() and chk["dense"].all()
    assert p.valid.sum() == ex.height


def test_sample_groups_keeps_whole_groups_deterministic():
    ex = make_examples(1200, seed=4)
    a, b = sample_groups(ex, 50, seed=3), sample_groups(ex, 50, seed=3)
    assert a.equals(b)
    assert a.select(GROUP_KEYS).unique().height == 50
    assert a.height == 50 * 6


# ------------------------------------------------------------------ construction guarantees
def test_monotone_eta_and_non_crossing_by_construction():
    g = torch.Generator().manual_seed(0)
    B, K = 64, 12
    z, lo, hi = (torch.randn(B, K, generator=g) * 3 for _ in range(3))
    h = torch.cumsum(torch.rand(B, K, generator=g) * 20 - 3, dim=1)     # even non-monotone h
    q = quantiles_from_head(z, lo, hi, h)
    eta = q[..., 1] + h
    assert (eta[:, 1:] - eta[:, :-1] >= -1e-4).all()   # fp32 round-off only
    assert (q[..., 0] <= q[..., 1]).all() and (q[..., 1] <= q[..., 2]).all()


def test_predict_monotone_and_ordered_rows():
    ex = _shuffled(900, seed=5)
    m = SeqNet(**FAST).fit(ex, epochs=1, log=None)
    raw = m.predict(ex, order=False)
    assert raw.schema == pl.Schema(PRED_SCHEMA) and raw.height == ex.height
    d = pl.concat([ex.select(GROUP_KEYS + ["target_seq", "horizon_min"]), raw], how="horizontal")
    d = d.with_columns((pl.col("horizon_min") + pl.col("q50")).alias("eta")).sort(GROUP_KEYS + ["target_seq"])
    inc = d.group_by(GROUP_KEYS).agg((pl.col("eta").diff().drop_nulls() >= -1e-3).all().alias("ok"))
    assert inc["ok"].all()
    assert (raw["q10"] <= raw["q50"]).all() and (raw["q50"] <= raw["q90"]).all()
    out = m.predict(ex)          # with tle.models.order.monotone post-step
    assert (out["q10"] <= out["q50"]).all() and (out["q50"] <= out["q90"]).all()


def test_masked_loss_ignores_ineligible_targets():
    q = torch.randn(4, 5, 3)
    r = torch.randn(4, 5)
    mask = torch.rand(4, 5) > 0.4
    mask[0, 0] = True
    r_bad = torch.where(mask, r, torch.full_like(r, float("nan")))
    q_bad = torch.where(mask[..., None], q, torch.full_like(q, 1e6))
    a, b = pinball_loss(q, r, mask), pinball_loss(q_bad, r_bad, mask)
    assert torch.isfinite(b) and torch.allclose(a, b)
    ref = pinball_loss(q[mask][None], r[mask][None], torch.ones(1, int(mask.sum()), dtype=torch.bool))
    assert torch.allclose(a, ref)


# ------------------------------------------------------------------ learning + io
@pytest.fixture(scope="module")
def tiny():
    tr = make_examples(3000, seed=1)
    m = SeqNet(**FAST).fit(tr, tr, epochs=60, log=None)
    return tr, m


def test_tiny_model_overfits(tiny):
    tr, m = tiny
    pred = m.predict(tr)
    base = _mae(tr, pl.DataFrame({"q50": np.zeros(tr.height)}))
    assert _mae(tr, pred) < 0.6 * base
    h = m.history
    assert h[-1]["train_pinball"] < 0.6 * h[0]["train_pinball"]


def test_save_load_identical(tiny, tmp_path):
    tr, m = tiny
    ex = tr.sample(fraction=1.0, shuffle=True, seed=9)
    a = m.predict(ex)
    m2 = SeqNet.load(m.save(tmp_path / "sn"))
    b = m2.predict(ex)
    assert a.equals(b)


# ------------------------------------------------------------------ own history
def _events_and_groups():
    t0 = datetime(2026, 1, 1, 6, tzinfo=UTC)
    rows = []
    for run in ("A", "B"):
        for i in range(10):           # seq 1..5, ARR then DEP
            seq, ev = i // 2 + 1, ("ARR", "DEP")[i % 2]
            rows.append((run, seq, ev, t0 + timedelta(minutes=10 * i), float(i + (100 if run == "B" else 0))))
    events = pl.DataFrame(rows, schema={"run_id": pl.Utf8, "seq": pl.Int16, "event": pl.Utf8,
                                        "occurred_at": pl.Datetime("ms", "UTC"), "delay_min": pl.Float32},
                          orient="row")
    groups = pl.DataFrame({
        "run_id": ["A", "B", "A", "Z"], "issue_seq": [3, 1, 2, 1], "issue_event": ["DEP", "ARR", "DEP", "ARR"],
        "issue_at": [t0 + timedelta(minutes=80), t0 + timedelta(minutes=2), t0 + timedelta(minutes=30),
                     t0], "n_reported_so_far": [6, 1, 3, 1],      # A/seq2/DEP has rank 4, not 3
    }, schema_overrides={"issue_seq": pl.Int16, "issue_at": pl.Datetime("ms", "UTC")})
    return events, groups


def test_history_point_in_time_and_alignment():
    events, groups = _events_and_groups()
    H = build_history(groups, events, hist_len=8)
    # group 0: run A rank 6 -> events 0..5 (6 present), newest = issuing event (delay 5, 30 min old)
    assert H[0, :, 4].tolist() == [0, 0, 1, 1, 1, 1, 1, 1]
    np.testing.assert_allclose(H[0, -1, 0] * 30, 5.0)
    np.testing.assert_allclose(H[0, -1, 1] * 60, 30.0)
    np.testing.assert_allclose(H[0, :, 0][H[0, :, 4] > 0] * 30, [0, 1, 2, 3, 4, 5])
    assert (H[0, :, 1][H[0, :, 4] > 0] >= 0).all()                  # nothing after issue
    # group 1: run B first event only
    assert H[1, :, 4].sum() == 1 and np.isclose(H[1, -1, 0] * 30, 100.0)
    # group 2: rank/issuing-event mismatch -> empty; group 3: unknown run -> empty
    assert H[2].sum() == 0 and H[3].sum() == 0


def test_fit_with_history_flag_runs():
    ex = make_examples(600, seed=7)
    g = ex.select(GROUP_KEYS + ["n_reported_so_far"]).unique()
    events = (g.select("run_id", pl.col("issue_seq").alias("seq"), pl.col("issue_event").alias("event"),
                       (pl.col("issue_at") - pl.duration(minutes=2)).alias("occurred_at"),
                       pl.lit(5.0, dtype=pl.Float32).alias("delay_min"))
              .sort("run_id", "occurred_at"))
    m = SeqNet(**FAST, use_history=True).fit(ex, epochs=1, events=events, log=None)
    p = m.predict(ex, events=events)
    assert p.height == ex.height and p["q50"].null_count() == 0
    with pytest.raises(ValueError):
        m.predict(ex)


# ------------------------------------------------------------------ device (C32)
def test_device_resolution_cpu_and_amp_off_on_cpu():
    from tle.models.seqnet.train import resolve_amp, resolve_device
    assert resolve_device("cpu").type == "cpu"
    assert resolve_device("auto").type == ("cuda" if torch.cuda.is_available() else "cpu")
    assert resolve_amp("auto", torch.device("cpu")) is None
    assert resolve_amp("bf16", torch.device("cpu")) is None


def test_head_stays_fp32_under_autocast():
    # bf16 cannot resolve minutes at large horizons: the ETA cumsum must not run in bf16
    ex = make_examples(300, seed=3)
    m = SeqNet(**FAST).fit(ex, epochs=1, log=None)
    p = pack(ex, m.stats)
    b = {k: torch.from_numpy(getattr(p, k)) for k in ("g_num", "g_cat", "t_num", "h")}
    with torch.autocast("cpu", dtype=torch.bfloat16):
        q = m.net(b["g_num"], b["g_cat"], b["t_num"], b["h"] + 600.0)
    assert q.dtype == torch.float32


@pytest.mark.skipif(not torch.cuda.is_available(), reason="no CUDA device")
def test_cuda_amp_fit_predict_and_cpu_reload(tmp_path):
    ex = make_examples(900, seed=11)
    m = SeqNet(**{**FAST, "device": "cuda", "amp": "auto"}).fit(ex, ex, epochs=3, log=None)
    assert m.device_info["device"].startswith("cuda") and m.device_info["amp"] in ("bfloat16", "float16")
    assert next(m.net.parameters()).is_cuda
    a = m.predict(ex)
    assert a.height == ex.height and a["q50"].null_count() == 0
    m2 = SeqNet.load(m.save(tmp_path / "g"))
    m2.params["device"] = "cpu"
    b = m2.predict(ex)
    np.testing.assert_allclose(a["q50"].to_numpy(), b["q50"].to_numpy(), atol=1e-2)
