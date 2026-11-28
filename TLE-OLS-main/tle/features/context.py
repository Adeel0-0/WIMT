"""Point-in-time corridor / network context features (card C12, contract.CONTEXT_FEATURES).

`add_context(ex, lake, source, dates=...)` adds the 9 ctx_* columns to a forecast-example
frame without changing its row order or count.

Evidence
  * REPORTED ARR/DEP observations of ALL runs in the lake (not only sampled runs, and
    including runs with an `exception` row: they were still real trains on the line).
  * Read for service dates [first - margin_before, last + margin_after] (default 3 / 1 days):
    runs last up to ~3 days and an IST service date starts at 18:30 UTC of the previous
    day, so with a 1-day margin ~1-3% of the trains running at a given moment would be
    missing. More evidence only ever adds trains; every use is still point-in-time.
  * Usable for a forecast issued at T  iff  occurred_at + lag <= T  and run_id differs
    from the example's run. Windows ("last 30 / 60 min") are on occurred_at:
    T - W < occurred_at <= T - lag. "<= 120 min back" for the ahead train likewise means
    occurred_at >= T - 120 min.
  * "Next stop" of a run at seq s = that run's next scheduled stop after s (= seq s + 1;
    sequences are contiguous apart from ~0.6% of runs). Another train's departure from X
    counts as X -> Y iff Y is ITS next scheduled stop.

Definitions (all as of issue_at = T; minutes; delays from `delay_min`)
  ctx_ahead_headway_min   T - occurred_at of the last other-run DEP from issue_station with
                          next stop = this run's next stop, if occurred_at >= T - 120 min.
  ctx_ahead_delay         that departure's delay.
  ctx_ahead_trend         ahead run's (delay at its latest usable report) - (delay at the
                          report before it), reports ordered (occurred_at, seq, ARR<DEP).
                          Null if it has only one usable report.
  ctx_same_dir_30m        # other-run DEPs issue_station -> next stop in the 30-min window.
  ctx_opp_dir_30m         # other-run DEPs next stop -> issue_station in the 30-min window.
  ctx_issue_stn_delay_med_60m   median delay of other runs' ARR+DEP reports at
                          issue_station in the 60-min window.
  ctx_target_arrivals_30m       # other runs' ARR reports at target_station, 30-min window.
  ctx_target_stn_delay_med_60m  median delay of other runs' ARR+DEP reports at
                          target_station, 60-min window.
  ctx_net_delay_med_60m   median delay of ALL other runs' reports network-wide, 60-min window.
Counts are 0 when nothing qualifies (null only when the issue run has no next stop);
headway / delays / medians / trend are null when there is no evidence.
Medians follow polars: mean of the two middle values for an even count.

Exactness: everything is exact (no approximation).
  * headway / ahead: join_asof (backward, by station pair); if the match is the example's
    own run, the precomputed "previous row of a different run" is taken instead.
  * counts: two asof lookups of a per-key cumulative counter (count = c(T-lag) - c(T-W)),
    computed per distinct key and time, then the own run's contribution is subtracted
    (own events found by joining on run_id + station).
  * station medians: range join through 60-min time buckets (each window touches <= 2
    buckets). Issue-level windows exclude the own run by construction; target-level ones are
    computed per distinct (target_station, issue_at) and recomputed excluding the own run only
    for the (rare) keys where the own run reported at the target station in the window
    (possible in v2 stale-evidence examples).
  * network median: minute x delay histogram with cumulative sums over time (occurred_at is
    whole minutes and delay_min integer, so window counts are exact); own reports are
    subtracted per query. Delays are clipped to [-300, 2000] for the histogram only, which
    cannot move a median unless more than half the network is beyond the clip.
"""
from __future__ import annotations

import time
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import polars as pl

from tle.features import contract as C
from tle.lake import scan

MS_MIN = 60_000
AHEAD_MAX_MIN = 120
WIN_COUNT_MIN = 30
WIN_MED_MIN = 60
_EV_RANK = {"ARR": 0, "DEP": 1}
_DMIN, _DMAX = -300, 2000
_CHUNK = 200_000


# ----------------------------------------------------------------------------- helpers
def _date_bounds(dates) -> tuple[date, date]:
    if isinstance(dates, tuple):
        return dates[0], dates[1]
    ds = sorted(dates)
    return ds[0], ds[-1]


def _ms(col: str) -> pl.Expr:
    return pl.col(col).dt.epoch("ms").cast(pl.Int64)


def _null_ctx(ex: pl.DataFrame) -> pl.DataFrame:
    return ex.with_columns(pl.lit(None, dtype=t).alias(c) for c, t in C.CONTEXT_FEATURES.items())


def load_evidence(lake: Path, source: str, ev_dates: tuple[date, date], t_max_ms: int | None = None):
    """(evidence, schedule-next-stop) frames for service dates ev_dates (inclusive)."""
    src = [source]
    sched = (
        scan(lake, "schedule_rev", dates=ev_dates, sources=src)
        .select("run_id", "seq", "station")
        .sort("run_id", "seq")
        .with_columns(pl.col("station").shift(-1).over("run_id").alias("next_station"))
        .collect()
    )
    obs = (
        scan(lake, "observation", dates=ev_dates, sources=src)
        .filter(pl.col("reported").fill_null(False) & pl.col("event").is_in(["ARR", "DEP"])
                & pl.col("occurred_at").is_not_null())
        .select("run_id", "seq", "station", "event", _ms("occurred_at").alias("occ"),
                pl.col("delay_min").cast(pl.Float64).alias("delay"))
    )
    if t_max_ms is not None:
        obs = obs.filter(pl.col("occ") <= t_max_ms)
    obs = obs.collect().unique(["run_id", "seq", "event"], keep="first", maintain_order=True)
    ev = (
        obs.join(sched.select("run_id", "seq", pl.col("station").alias("_ss"), "next_station"),
                 on=["run_id", "seq"], how="left")
        .with_columns(pl.coalesce("_ss", "station").alias("station"),
                      pl.col("event").replace_strict(_EV_RANK, return_dtype=pl.Int8).alias("_rk"))
        .drop("_ss")
        .sort("occ", "run_id", "seq", "_rk")
    )
    return ev, sched


def _window_count(q: pl.DataFrame, ev: pl.DataFrame, qkey: list[str], ekey: list[str],
                  win_ms: int, lag_ms: int) -> pl.DataFrame:
    """q: (qid, run_id, t, *qkey). Count ev rows with same key, t-win < occ <= t-lag,
    run_id != q.run_id. Returns (qid, n) for every qid (null where a key is null)."""
    base = q.filter(pl.all_horizontal(pl.col(k).is_not_null() for k in qkey))
    if ev.height == 0 or base.height == 0:
        return q.select("qid", pl.when(pl.all_horizontal(pl.col(k).is_not_null() for k in qkey))
                        .then(0).otherwise(None).cast(pl.Int64).alias("n"))
    rk = [f"_k{i}" for i in range(len(ekey))]
    evk = ev.select("run_id", *[pl.col(a).alias(b) for a, b in zip(ekey, rk)], "occ")
    evc = (evk.select(*rk, "occ").sort(*rk, "occ")
           .with_columns((pl.int_range(pl.len()).over(rk) + 1).alias("_c"))
           .sort("occ"))
    # per distinct (key, t): with-own counts
    k = base.select(*qkey, "t").unique()
    out = {}
    for name, off in (("hi", lag_ms), ("lo", win_ms)):
        kk = k.with_columns((pl.col("t") - off).alias("_tt")).sort("_tt")
        j = kk.join_asof(evc, left_on="_tt", right_on="occ", by_left=qkey, by_right=rk,
                         strategy="backward", check_sortedness=False)
        out[name] = j.select(*qkey, "t", pl.col("_c").fill_null(0).alias(f"_c_{name}"))
    kc = out["hi"].join(out["lo"], on=[*qkey, "t"], how="inner").with_columns(
        (pl.col("_c_hi") - pl.col("_c_lo")).clip(lower_bound=0).alias("_n"))
    res = base.join(kc.select(*qkey, "t", "_n"), on=[*qkey, "t"], how="left")
    # own contribution
    own = (base.select("qid", "run_id", "t", *qkey)
           .join(evk, left_on=["run_id", *qkey], right_on=["run_id", *rk], how="inner")
           .filter((pl.col("occ") > pl.col("t") - win_ms) & (pl.col("occ") <= pl.col("t") - lag_ms))
           .group_by("qid").agg(pl.len().alias("_own")))
    res = res.join(own, on="qid", how="left").select(
        "qid", (pl.col("_n") - pl.col("_own").fill_null(0)).alias("n"))
    return q.select("qid").join(res, on="qid", how="left")


def _window_median(q: pl.DataFrame, ev: pl.DataFrame, qkey: str, ekey: str, win_ms: int,
                   lag_ms: int, exclude_own: bool) -> pl.DataFrame:
    """q: (qid, t, qkey[, run_id]). Median ev.delay at same station, t-win < occ <= t-lag
    (excluding q.run_id if exclude_own). Returns (qid, med) for qids with evidence."""
    evb = (ev.filter(pl.col("delay").is_not_null())
           .select(pl.col(ekey).alias("_stn"), "occ", pl.col("run_id").alias("_rr"), "delay")
           .with_columns((pl.col("occ") // win_ms).alias("_b")))
    parts = []
    cols = ["qid", "t", qkey] + (["run_id"] if exclude_own else [])
    qq = q.select(cols).filter(pl.col(qkey).is_not_null())
    for i in range(0, qq.height, _CHUNK):
        c = qq.slice(i, _CHUNK).with_columns(
            pl.concat_list(((pl.col("t") - win_ms) // win_ms), ((pl.col("t") - lag_ms) // win_ms))
            .list.unique().alias("_b")).explode("_b")
        j = c.join(evb, left_on=[qkey, "_b"], right_on=["_stn", "_b"], how="inner").filter(
            (pl.col("occ") > pl.col("t") - win_ms) & (pl.col("occ") <= pl.col("t") - lag_ms))
        if exclude_own:
            j = j.filter(pl.col("_rr") != pl.col("run_id"))
        parts.append(j.group_by("qid").agg(pl.col("delay").median().alias("med")))
    if not parts:
        return pl.DataFrame(schema={"qid": pl.UInt32, "med": pl.Float64})
    return pl.concat(parts)


def _net_median(q: pl.DataFrame, ev: pl.DataFrame, win_ms: int, lag_ms: int) -> np.ndarray:
    """q: (qid 0..n-1 in order, run_id, t). Exact network-wide median of other runs' delays
    with t-win < occ <= t-lag via a cumulative minute x delay histogram. NaN = no evidence."""
    n = q.height
    out = np.full(n, np.nan)
    e = ev.filter(pl.col("delay").is_not_null())
    if n == 0 or e.height == 0:
        return out
    t = q["t"].to_numpy()
    m_lo_all = (int(t.min()) - win_ms) // MS_MIN
    m_hi_all = (int(t.max()) - lag_ms) // MS_MIN
    e = e.filter((pl.col("occ") // MS_MIN > m_lo_all) & (pl.col("occ") // MS_MIN <= m_hi_all))
    if e.height == 0:
        return out
    dmin = max(_DMIN, int(e["delay"].min()))
    dmax = min(_DMAX, int(e["delay"].max()))
    nb = dmax - dmin + 1
    nm = m_hi_all - m_lo_all  # minutes m_lo_all+1 .. m_hi_all -> rows 1..nm
    em = (e["occ"].to_numpy() // MS_MIN - m_lo_all).astype(np.int64)          # 1..nm
    eb = (np.clip(e["delay"].to_numpy(), dmin, dmax) - dmin).astype(np.int64)
    hist = np.bincount(em * nb + eb, minlength=(nm + 1) * nb).reshape(nm + 1, nb).astype(np.int32)
    cum = np.cumsum(hist, axis=0, dtype=np.int32)                                # row r = minutes <= r
    k_hi = (t - lag_ms) // MS_MIN - m_lo_all
    k_lo = np.clip((t - win_ms) // MS_MIN - m_lo_all, 0, nm)
    # own reports inside each query's window
    own = (q.with_row_index("_i").select("_i", "run_id", "t")
           .join(e.select("run_id", "occ", "delay"), on="run_id", how="inner")
           .filter((pl.col("occ") > pl.col("t") - win_ms) & (pl.col("occ") <= pl.col("t") - lag_ms)))
    oi = own["_i"].to_numpy().astype(np.int64)
    ob = (np.clip(own["delay"].to_numpy(), dmin, dmax) - dmin).astype(np.int64)
    vals = np.arange(dmin, dmax + 1, dtype=np.float64)
    step = max(1, 20_000_000 // nb)
    for s in range(0, n, step):
        sl = slice(s, min(n, s + step))
        H = cum[k_hi[sl]] - cum[k_lo[sl]]
        m = (oi >= s) & (oi < sl.stop)
        if m.any():
            np.subtract.at(H, (oi[m] - s, ob[m]), 1)
        cnt = H.sum(axis=1)
        cs = np.cumsum(H, axis=1)
        k1 = (cnt - 1) // 2
        k2 = cnt // 2
        i1 = (cs <= k1[:, None]).sum(axis=1)
        i2 = (cs <= k2[:, None]).sum(axis=1)
        ok = cnt > 0
        i1 = np.minimum(i1, nb - 1)
        i2 = np.minimum(i2, nb - 1)
        med = (vals[i1] + vals[i2]) / 2.0
        out[sl] = np.where(ok, med, np.nan)
    return out


# ----------------------------------------------------------------------------- main
def add_context(
    ex: pl.DataFrame,
    lake: Path,
    source: str,
    *,
    dates,
    lag: timedelta = C.LAG,
    stats: dict | None = None,
    margin_days: tuple[int, int] = (3, 1),
) -> pl.DataFrame:
    """Return `ex` (same rows, same order) with all contract.CONTEXT_FEATURES columns added.

    `ex` needs run_id, issue_seq, issue_station, issue_event, issue_at, target_station.
    `dates` = the service dates `ex` was built for ((lo, hi) tuple or list).
    If `stats` is a dict, ctx_* counters / null shares / seconds are written into it.
    """
    t0 = time.time()
    st = stats if stats is not None else {}
    ex = ex.drop([c for c in C.CONTEXT_FEATURES if c in ex.columns])
    if ex.height == 0:
        return _null_ctx(ex)
    lag_ms = int(lag.total_seconds() * 1000)
    lo_d, hi_d = _date_bounds(dates)
    ev_dates = (lo_d - timedelta(days=margin_days[0]), hi_d + timedelta(days=margin_days[1]))
    t_max = int(ex.select(_ms("issue_at").max()).item())
    ev, sched = load_evidence(Path(lake), source, ev_dates, t_max_ms=t_max - lag_ms)
    t_load = time.time()

    # ---- issue level: one row per distinct issue event
    iss = (ex.select("run_id", "issue_seq", "issue_station", "issue_event", "issue_at")
           .unique(maintain_order=True).with_row_index("qid")
           .with_columns(_ms("issue_at").alias("t"))
           .join(sched.select("run_id", pl.col("seq").alias("issue_seq"), "next_station"),
                 on=["run_id", "issue_seq"], how="left"))
    iss = iss.sort("qid")
    dep = ev.filter((pl.col("event") == "DEP") & pl.col("next_station").is_not_null())

    # ahead train
    dk = (dep.select("station", "next_station", "occ", "run_id", "delay")
          .sort("station", "next_station", "occ", "run_id").with_row_index("_idx"))
    seg = (pl.col("station") != pl.col("station").shift(1)) | \
          (pl.col("next_station") != pl.col("next_station").shift(1)) | \
          (pl.col("run_id") != pl.col("run_id").shift(1))
    keyb = (pl.col("station") != pl.col("station").shift(1)) | \
           (pl.col("next_station") != pl.col("next_station").shift(1))
    dk = dk.with_columns(seg.fill_null(True).cum_sum().alias("_seg"),
                         keyb.fill_null(True).cum_sum().alias("_kseg"))
    dk = dk.with_columns(pl.col("_idx").min().over("_seg").cast(pl.Int64).alias("_seg0"))
    dk = dk.with_columns(
        pl.when((pl.col("_seg0") > 0)
                & (pl.col("_kseg").gather((pl.col("_seg0") - 1).clip(lower_bound=0)) == pl.col("_kseg")))
        .then(pl.col("_seg0") - 1).otherwise(None).cast(pl.UInt32).alias("_prev_diff"))
    qa = (iss.filter(pl.col("next_station").is_not_null())
          .select("qid", pl.col("run_id").alias("_own"), "t", "issue_station", "next_station")
          .with_columns((pl.col("t") - lag_ms).alias("_tt")).sort("_tt"))
    ja = qa.join_asof(dk.select("station", "next_station", "occ", "run_id", "_idx", "_prev_diff").sort("occ"),
                      left_on="_tt", right_on="occ", by_left=["issue_station", "next_station"],
                      by_right=["station", "next_station"], strategy="backward", check_sortedness=False)
    ja = ja.with_columns(
        pl.when(pl.col("run_id") == pl.col("_own")).then(pl.col("_prev_diff"))
        .otherwise(pl.col("_idx")).alias("_j"))
    ja = ja.select("qid", "t", "_j").join(
        dk.select(pl.col("_idx").alias("_j"), pl.col("occ").alias("_aocc"),
                  pl.col("run_id").alias("_arun"), pl.col("delay").alias("_adelay")),
        on="_j", how="left")
    ja = ja.filter(pl.col("_aocc").is_not_null() & (pl.col("_aocc") >= pl.col("t") - AHEAD_MAX_MIN * MS_MIN))
    # ahead trend: ahead run's latest two usable reports
    evr = (ev.select("run_id", "occ", "delay")
           .with_columns(pl.col("delay").shift(1).over("run_id").alias("_dprev")))  # ev sorted (occ, seq, rk)
    jt = (ja.select("qid", "_arun", (pl.col("t") - lag_ms).alias("_tt")).sort("_tt")
          .join_asof(evr, left_on="_tt", right_on="occ", by_left="_arun", by_right="run_id",
                     strategy="backward", check_sortedness=False)
          .select("qid", (pl.col("delay") - pl.col("_dprev")).alias("_atrend")))
    ahead = ja.join(jt, on="qid", how="left").select(
        "qid",
        ((pl.col("t") - pl.col("_aocc")) / MS_MIN).cast(pl.Float32).alias("ctx_ahead_headway_min"),
        pl.col("_adelay").cast(pl.Float32).alias("ctx_ahead_delay"),
        pl.col("_atrend").cast(pl.Float32).alias("ctx_ahead_trend"))

    qi = iss.select("qid", "run_id", "t", "issue_station", "next_station")
    w30, w60 = WIN_COUNT_MIN * MS_MIN, WIN_MED_MIN * MS_MIN
    same = _window_count(qi, dep, ["issue_station", "next_station"], ["station", "next_station"], w30, lag_ms)
    opp = _window_count(qi, dep, ["next_station", "issue_station"], ["station", "next_station"], w30, lag_ms)
    imed = _window_median(qi, ev, "issue_station", "station", w60, lag_ms, exclude_own=True)
    nmed = _net_median(qi.select("qid", "run_id", "t"), ev, w60, lag_ms)
    feat_i = (iss.select("qid", "run_id", "issue_seq", "issue_station", "issue_event", "issue_at")
              .join(ahead, on="qid", how="left")
              .join(same.select("qid", pl.col("n").cast(pl.Int16).alias("ctx_same_dir_30m")), on="qid", how="left")
              .join(opp.select("qid", pl.col("n").cast(pl.Int16).alias("ctx_opp_dir_30m")), on="qid", how="left")
              .join(imed.select("qid", pl.col("med").cast(pl.Float32).alias("ctx_issue_stn_delay_med_60m")),
                    on="qid", how="left")
              .with_columns(pl.Series("ctx_net_delay_med_60m", nmed, dtype=pl.Float64)
                            .fill_nan(None).cast(pl.Float32))
              .drop("qid"))
    t_issue = time.time()

    # ---- target level: per distinct (target_station, issue_at); own run fixed up after
    arr = ev.filter(pl.col("event") == "ARR")
    tk = (ex.select("target_station", "issue_at").unique().with_row_index("qid")
          .with_columns(_ms("issue_at").alias("t"), pl.lit(None, dtype=pl.Utf8).alias("run_id")))
    tcnt = _window_count(tk, arr, ["target_station"], ["station"], w30, lag_ms)
    tmed = _window_median(tk, ev, "target_station", "station", w60, lag_ms, exclude_own=False)
    feat_t = (tk.select("qid", "target_station", "issue_at")
              .join(tcnt.select("qid", pl.col("n").alias("_tn")), on="qid", how="left")
              .join(tmed.select("qid", pl.col("med").alias("_tm")), on="qid", how="left")
              .drop("qid"))
    # own run's reports at its target station inside the 60-min window (rare)
    trip = (ex.select("run_id", "target_station", "issue_at").unique()
            .with_columns(_ms("issue_at").alias("t")))
    own_t = (trip.join(ev.select("run_id", pl.col("station").alias("target_station"), "occ", "event"),
                       on=["run_id", "target_station"], how="inner")
             .filter((pl.col("occ") > pl.col("t") - w60) & (pl.col("occ") <= pl.col("t") - lag_ms)))
    own_arr = (own_t.filter((pl.col("event") == "ARR") & (pl.col("occ") > pl.col("t") - w30))
               .group_by("run_id", "target_station", "issue_at").agg(pl.len().alias("_own_arr")))
    flag = own_t.select("run_id", "target_station", "issue_at", "t").unique().with_row_index("qid")
    if flag.height:
        fmed = _window_median(flag, ev, "target_station", "station", w60, lag_ms, exclude_own=True)
        fix = (flag.join(fmed, on="qid", how="left")
               .select("run_id", "target_station", "issue_at", pl.col("med").alias("_tm_own"),
                       pl.lit(True).alias("_flag")))
    else:
        fix = pl.DataFrame(schema={"run_id": pl.Utf8, "target_station": pl.Utf8, "issue_at": C.UTC_TS,
                                   "_tm_own": pl.Float64, "_flag": pl.Boolean})
    t_target = time.time()

    # ---- join back (row order preserved via a row index)
    out = (ex.with_row_index("_row")
           .join(feat_i, on=["run_id", "issue_seq", "issue_station", "issue_event", "issue_at"], how="left")
           .join(feat_t, on=["target_station", "issue_at"], how="left")
           .join(own_arr, on=["run_id", "target_station", "issue_at"], how="left")
           .join(fix, on=["run_id", "target_station", "issue_at"], how="left")
           .sort("_row")
           .with_columns(
               (pl.col("_tn") - pl.col("_own_arr").fill_null(0)).cast(pl.Int16).alias("ctx_target_arrivals_30m"),
               pl.when(pl.col("_flag").fill_null(False)).then(pl.col("_tm_own")).otherwise(pl.col("_tm"))
               .cast(pl.Float32).alias("ctx_target_stn_delay_med_60m"))
           .drop("_row", "_tn", "_tm", "_own_arr", "_tm_own", "_flag"))
    out = out.with_columns(pl.col(c).cast(t) for c, t in C.CONTEXT_FEATURES.items())
    assert out.height == ex.height

    st["ctx_rows"] = st.get("ctx_rows", 0) + out.height
    st["ctx_issue_events"] = st.get("ctx_issue_events", 0) + iss.height
    st["ctx_target_keys"] = st.get("ctx_target_keys", 0) + tk.height
    st["ctx_target_own_fixed"] = st.get("ctx_target_own_fixed", 0) + flag.height
    st["ctx_evidence_rows"] = st.get("ctx_evidence_rows", 0) + ev.height
    nulls = out.select(pl.col(c).null_count() for c in C.CONTEXT_FEATURES).row(0)
    prev_rows = st.get("_ctx_null_rows", 0)
    acc = st.setdefault("_ctx_null_counts", {c: 0 for c in C.CONTEXT_FEATURES})
    for c, k in zip(C.CONTEXT_FEATURES, nulls):
        acc[c] += int(k)
    st["_ctx_null_rows"] = prev_rows + out.height
    st["ctx_null_share"] = {c: round(acc[c] / st["_ctx_null_rows"], 4) for c in C.CONTEXT_FEATURES}
    sec = st.setdefault("ctx_seconds", {"load": 0.0, "issue": 0.0, "target": 0.0, "total": 0.0})
    tn = time.time()
    sec["load"] = round(sec["load"] + t_load - t0, 2)
    sec["issue"] = round(sec["issue"] + t_issue - t_load, 2)
    sec["target"] = round(sec["target"] + t_target - t_issue, 2)
    sec["total"] = round(sec["total"] + tn - t0, 2)
    return out
