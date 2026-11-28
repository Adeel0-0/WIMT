"""Group packing for SeqNet (card C13, design §9.6).

One sample = one forecast group (run_id, issue_seq, issue_event, issue_at) with its K target
rows sorted by target_seq, padded to K slots and masked. Everything is vectorised with numpy
(no Python loop per group).

Inputs per group
  g_num  (G, Fg)    forecast-level numerics (standardised with train stats, NaN -> 0) followed
                    by one missing flag per numeric, then hour sin/cos and issue_event==DEP.
  g_cat  (G, 2)     weekday (0..6, 7 = unknown) and category index (0 = unknown / null).
  t_num  (G, K, Ft) per-target numerics (standardised, NaN -> 0) + missing flags.
  h      (G, K)     horizon_min (raw minutes): the carry-forward ETA in minutes after issue_at,
                    so r = eta - h. Used to anchor the monotone ETA head.
  r      (G, K)     target residual (NaN where unknown); `lab` (G, K) loss mask
                    (valid slot & label_eligible & r finite); `valid` (G, K) slot mask.
  hist   (G, L, 5)  optional own-history sequence (see build_history), or None.
  row_g, row_k      for every input row (original order): its group and slot, used to
                    scatter group outputs back to rows.

The own-history sequence (optional) uses this run's last <= L reported ARR/DEP events up to
AND INCLUDING the issuing event. The builder numbers a run's reported events in the order
(occurred_at, seq, ARR before DEP) and `n_reported_so_far` is the 1-based rank of the issuing
event, so the history is events [n - L, n) of the run in that same order: nothing after the
issuing event is ever read (point-in-time safe, also for stale v2 evidence).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import polars as pl

from tle.features.contract import CONTEXT_FEATURES
from tle.models.order import GROUP_KEYS

G_NUM = ["d_last", "d_prev", "d_trend", "dwell_over_min", "evidence_age_min", "n_reported_so_far",
         "progress", "stops_total", "hist_issue_delay_med",
         "ctx_ahead_headway_min", "ctx_ahead_delay", "ctx_ahead_trend", "ctx_same_dir_30m",
         "ctx_opp_dir_30m", "ctx_issue_stn_delay_med_60m", "ctx_net_delay_med_60m"]
T_NUM = ["sched_gap_min", "stops_ahead", "horizon_min", "target_day_offset", "hist_target_delay_med",
         "hist_delta_med", "hist_station_delay_med", "log1p_hist_n",
         "ctx_target_arrivals_30m", "ctx_target_stn_delay_med_60m"]
HIST_LEN = 8
HIST_FEATS = 5            # delay/30, minutes before issue/60, seq gap/10, is_ARR, present
_EV_RANK = {"ARR": 0, "DEP": 1}

assert all(c in CONTEXT_FEATURES for c in G_NUM + T_NUM if c.startswith("ctx_"))


@dataclass
class Packed:
    g_num: np.ndarray
    g_cat: np.ndarray
    t_num: np.ndarray
    h: np.ndarray
    r: np.ndarray
    lab: np.ndarray
    valid: np.ndarray
    row_g: np.ndarray
    row_k: np.ndarray
    hist: np.ndarray | None = None
    groups: pl.DataFrame | None = field(default=None, repr=False)  # group keys, packed order

    @property
    def n_groups(self) -> int:
        return self.g_num.shape[0]

    @property
    def k(self) -> int:
        return self.t_num.shape[1]


# --------------------------------------------------------------------------- stats
def _num_frame(ex: pl.DataFrame, cols: list[str]) -> pl.DataFrame:
    exprs = []
    for c in cols:
        if c == "log1p_hist_n":
            exprs.append(pl.col("hist_n").cast(pl.Float64).clip(lower_bound=0).log1p().alias(c))
        elif c in ex.columns:
            exprs.append(pl.col(c).cast(pl.Float64).fill_nan(None).alias(c))
        else:
            exprs.append(pl.lit(None, dtype=pl.Float64).alias(c))
    return ex.select(exprs)


def fit_stats(ex: pl.DataFrame) -> dict:
    """Train-only standardisation stats + category vocabulary (JSON-serialisable)."""
    first = first_rows(ex)
    stats: dict = {"g_num": {}, "t_num": {}}
    for key, frame, cols in (("g_num", first, G_NUM), ("t_num", ex, T_NUM)):
        f = _num_frame(frame, cols)
        for c in cols:
            s = f.get_column(c).drop_nulls()
            mu = float(s.mean()) if s.len() else 0.0
            sd = float(s.std()) if s.len() > 1 else 1.0
            stats[key][c] = [mu, sd if sd and np.isfinite(sd) and sd > 1e-6 else 1.0]
    vocab = ex.get_column("category").cast(pl.Utf8).drop_nulls().unique().sort().to_list()
    stats["category_vocab"] = vocab
    return stats


def first_rows(ex: pl.DataFrame) -> pl.DataFrame:
    return ex.unique(subset=GROUP_KEYS, keep="first", maintain_order=True)


def _standardise(f: pl.DataFrame, cols: list[str], st: dict) -> np.ndarray:
    X = f.select(cols).to_numpy().astype(np.float64)
    miss = ~np.isfinite(X)
    mu = np.array([st[c][0] for c in cols])
    sd = np.array([st[c][1] for c in cols])
    Z = (X - mu) / sd
    Z[miss] = 0.0
    Z = np.clip(Z, -8.0, 8.0)
    return np.concatenate([Z, miss.astype(np.float64)], axis=1).astype(np.float32)


# --------------------------------------------------------------------------- packing
def pack(ex: pl.DataFrame, stats: dict, *, events: pl.DataFrame | None = None,
         hist_len: int = HIST_LEN) -> Packed:
    """Pack an example frame into padded group arrays (see module doc)."""
    n = ex.height
    keys = ex.select(GROUP_KEYS + ["target_seq"]).with_row_index("_row")
    order = keys.sort(GROUP_KEYS + ["target_seq", "_row"], nulls_last=True).get_column("_row").to_numpy()
    srt = ex[order]
    change = np.ones(n, dtype=bool)
    if n > 1:
        same = np.ones(n - 1, dtype=bool)
        for c in GROUP_KEYS:
            col = srt.get_column(c)
            a = col.to_physical().to_numpy() if col.dtype != pl.Utf8 else col.to_numpy()
            same &= (a[1:] == a[:-1])
        change[1:] = ~same
    gid_sorted = np.cumsum(change) - 1
    starts = np.flatnonzero(change)
    slot_sorted = np.arange(n) - starts[gid_sorted]
    G = len(starts)
    K = int(slot_sorted.max()) + 1 if n else 1

    first = srt[starts]
    # forecast level
    gn = _standardise(_num_frame(first, G_NUM), G_NUM, stats["g_num"])
    hour = first.get_column("hour_ist").cast(pl.Float64).fill_null(0).to_numpy()
    ang = 2 * np.pi * hour / 24.0
    dep = (first.get_column("issue_event") == "DEP").fill_null(False).to_numpy().astype(np.float32)
    g_num = np.concatenate([gn, np.sin(ang)[:, None], np.cos(ang)[:, None], dep[:, None]],
                           axis=1).astype(np.float32)
    wd = first.get_column("weekday").cast(pl.Int64).fill_null(7).to_numpy()
    wd = np.where((wd >= 0) & (wd < 7), wd, 7)
    vocab = stats["category_vocab"]
    cat = (first.get_column("category").cast(pl.Utf8)
           .replace_strict(vocab, list(range(1, len(vocab) + 1)), default=0, return_dtype=pl.Int64)
           .to_numpy())
    g_cat = np.stack([wd, cat], axis=1).astype(np.int64)

    # per target
    tn = _standardise(_num_frame(srt, T_NUM), T_NUM, stats["t_num"])
    t_num = np.zeros((G, K, tn.shape[1]), dtype=np.float32)
    t_num[gid_sorted, slot_sorted] = tn
    hv = srt.get_column("horizon_min").cast(pl.Float64).fill_nan(None).to_numpy().astype(np.float64)
    h = np.zeros((G, K), dtype=np.float32)
    h[gid_sorted, slot_sorted] = np.nan_to_num(hv, nan=0.0)
    rv = srt.get_column("r").cast(pl.Float64).fill_nan(None).to_numpy().astype(np.float64)
    el = srt.get_column("label_eligible").fill_null(False).to_numpy()
    r = np.full((G, K), np.nan, dtype=np.float32)
    r[gid_sorted, slot_sorted] = rv
    valid = np.zeros((G, K), dtype=bool)
    valid[gid_sorted, slot_sorted] = True
    lab = np.zeros((G, K), dtype=bool)
    lab[gid_sorted, slot_sorted] = el & np.isfinite(rv) & np.isfinite(hv)

    row_g = np.empty(n, dtype=np.int64)
    row_k = np.empty(n, dtype=np.int64)
    row_g[order] = gid_sorted
    row_k[order] = slot_sorted

    groups = first.select(GROUP_KEYS + ["n_reported_so_far", "d_last"])
    hist = build_history(groups, events, hist_len) if events is not None else None
    return Packed(g_num, g_cat, t_num, h, r, lab, valid, row_g, row_k, hist, groups)


def scatter(packed: Packed, q: np.ndarray) -> np.ndarray:
    """(G, K, C) group outputs -> (n_rows, C) in the original row order."""
    return q[packed.row_g, packed.row_k]


def sample_groups(ex: pl.DataFrame, max_groups: int | None, seed: int = 0) -> pl.DataFrame:
    """Deterministic subsample of whole forecast groups (row order preserved)."""
    if not max_groups:
        return ex
    g = ex.select(GROUP_KEYS).unique().sort(GROUP_KEYS)
    if g.height <= max_groups:
        return ex
    idx = np.sort(np.random.default_rng(seed).choice(g.height, size=max_groups, replace=False))
    return ex.join(g[idx], on=GROUP_KEYS, how="semi", maintain_order="left")


# --------------------------------------------------------------------------- own history
def load_events(lake: Path, dates, run_ids: pl.Series | None = None,
                source: str = "pjay_live") -> pl.DataFrame:
    """Reported ARR/DEP events per run, in the builder's order (tle.features.build).

    Same filters as the builder: reported, event in (ARR, DEP), occurred_at not null, inner
    join to schedule_rev on (run_id, seq); ordered by (run_id, occurred_at, seq, ARR<DEP).
    """
    from tle.lake import scan

    src = [source]
    obs = (scan(lake, "observation", dates=dates, sources=src)
           .filter(pl.col("reported").fill_null(False) & pl.col("event").is_in(["ARR", "DEP"])
                   & pl.col("occurred_at").is_not_null())
           .select("run_id", "seq", "event", "occurred_at", "delay_min"))
    sch = scan(lake, "schedule_rev", dates=dates, sources=src).select("run_id", "seq").unique()
    if run_ids is not None:
        rid = pl.DataFrame({"run_id": run_ids.unique()}).lazy()
        obs = obs.join(rid, on="run_id", how="semi")
        sch = sch.join(rid, on="run_id", how="semi")
    return (obs.join(sch, on=["run_id", "seq"], how="inner")
            .with_columns(pl.col("event").replace_strict(_EV_RANK, return_dtype=pl.Int8).alias("_rk"))
            .sort("run_id", "occurred_at", "seq", "_rk")
            .select("run_id", "seq", "event", "occurred_at", pl.col("delay_min").cast(pl.Float32))
            .collect())


def build_history(groups: pl.DataFrame, events: pl.DataFrame, hist_len: int = HIST_LEN) -> np.ndarray:
    """(G, L, 5) right-aligned (newest last) own-history features; zero rows = absent.

    `events` must be ordered per run as load_events returns it. A group whose event at rank
    n_reported_so_far is not its issuing (issue_seq, issue_event) gets an empty history.
    """
    G = groups.height
    out = np.zeros((G, hist_len, HIST_FEATS), dtype=np.float32)
    if G == 0 or events.height == 0:
        return out
    ev_run = events.get_column("run_id")
    runs, ridx = np.unique(ev_run.to_numpy().astype(str), return_inverse=True)
    starts = np.r_[0, np.flatnonzero(np.diff(ridx)) + 1]
    run_of_start = ridx[starts]
    if len(np.unique(run_of_start)) != len(run_of_start):
        raise ValueError("events must be grouped by run_id (use load_events)")
    run_start = np.full(len(runs), -1, dtype=np.int64)
    run_start[run_of_start] = starts
    run_len = np.zeros(len(runs), dtype=np.int64)
    run_len[run_of_start] = np.diff(np.r_[starts, len(ridx)])

    g_run = groups.get_column("run_id").to_numpy().astype(str)
    pos = np.searchsorted(runs, g_run)
    pos_c = np.clip(pos, 0, len(runs) - 1)
    found = (pos < len(runs)) & (runs[pos_c] == g_run)
    nrep = groups.get_column("n_reported_so_far").cast(pl.Int64).fill_null(0).to_numpy()
    last = run_start[pos_c] + nrep - 1                       # global index of the issuing event
    ok = found & (nrep >= 1) & (nrep <= run_len[pos_c])

    seq = events.get_column("seq").cast(pl.Int64).to_numpy()
    is_arr = (events.get_column("event") == "ARR").to_numpy()
    occ = events.get_column("occurred_at").dt.epoch("ms").to_numpy().astype(np.float64)
    dly = events.get_column("delay_min").cast(pl.Float64).fill_null(np.nan).to_numpy()
    li = np.where(ok, last, 0)
    g_seq = groups.get_column("issue_seq").cast(pl.Int64).to_numpy()
    g_arr = (groups.get_column("issue_event") == "ARR").to_numpy()
    ok &= (seq[li] == g_seq) & (is_arr[li] == g_arr)
    issue_ms = groups.get_column("issue_at").dt.epoch("ms").to_numpy().astype(np.float64)

    for j in range(hist_len):                                # j = 0 is the issuing event
        idx = last - j
        m = ok & (idx >= run_start[pos_c])
        ii = np.where(m, idx, 0)
        slot = hist_len - 1 - j
        d = dly[ii]
        out[:, slot, 0] = np.where(m, np.nan_to_num(d, nan=0.0) / 30.0, 0.0)
        out[:, slot, 1] = np.where(m, (issue_ms - occ[ii]) / 60000.0 / 60.0, 0.0)
        out[:, slot, 2] = np.where(m, (g_seq - seq[ii]) / 10.0, 0.0)
        out[:, slot, 3] = np.where(m, is_arr[ii], 0.0)
        out[:, slot, 4] = m.astype(np.float32)
    return np.clip(out, -20.0, 20.0)


__all__ = ["Packed", "G_NUM", "T_NUM", "HIST_LEN", "HIST_FEATS", "fit_stats", "first_rows", "pack",
           "scatter", "sample_groups", "load_events", "build_history"]
