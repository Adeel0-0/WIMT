"""C25: ops — incremental sync, prospective date selection, drift thresholds, promotion gate,
champion pointer (LakeEngine default) and daily exit codes. Synthetic, offline."""
from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from tests.test_pjay import ist, row, write
from tle.lake import read_manifest
from tle.ops import drift as D
from tle.ops import promote as PR
from tle.ops import prospective as P
from tle.ops import sync as S

NOW = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)


def day_rows(d: date, train: str = "12728", delay: int = 5):
    """One small completed run starting on `d` (file date = d)."""
    return [
        row(train, d, "completed", 1, "SC", sd=ist(d.year, d.month, d.day, 6, 0),
            ad=ist(d.year, d.month, d.day, 6, delay), dr=True, ddl=delay, q=0.9),
        row(train, d, "completed", 2, "KZJ", sa=ist(d.year, d.month, d.day, 8, 0),
            sd=ist(d.year, d.month, d.day, 8, 2), aa=ist(d.year, d.month, d.day, 8, delay),
            ad=ist(d.year, d.month, d.day, 8, delay + 2), ar=True, dr=True, adl=delay, ddl=delay, q=0.9),
        row(train, d, "completed", 3, "BZA", sa=ist(d.year, d.month, d.day, 10, 0),
            aa=ist(d.year, d.month, d.day, 10, delay), ar=True, adl=delay, q=0.9),
    ]


def put(src: Path, d: date, **kw) -> Path:
    p = src / "data" / f"{d:%Y}" / f"{d:%m}" / f"{d.isoformat()}.parquet"
    p.parent.mkdir(parents=True, exist_ok=True)
    write(p, day_rows(d, **kw))
    return p


def do_sync(lake, src):
    return S.sync(lake, str(src), now=NOW, log=None, published_at=None)


# ------------------------------------------------------------------------------- sync
def test_sync_picks_only_new_files_and_is_idempotent(tmp_path):
    src, lake = tmp_path / "src", tmp_path / "lake"
    d1, d2, d3 = date(2026, 11, 20), date(2026, 11, 21), date(2026, 11, 22)
    put(src, d1)
    put(src, d2)
    r1 = do_sync(lake, src)
    assert len(r1.new_files) == 2 and r1.changed_files == []
    assert r1.affected_dates == [d1, d2] and r1.last_file_date == d2
    assert r1.quarantine_rate == 0
    assert (lake / "events" / "actual" / f"service_date={d2}" / "source=pjay_live" / "part-0.parquet").exists()
    rec = read_manifest(lake)["files:pjay_live"]
    assert set(rec["files"]) == {f"data/2026/11/{d1}.parquet", f"data/2026/11/{d2}.parquet"}

    r2 = do_sync(lake, src)                       # nothing new -> no-op
    assert r2.ingested == [] and r2.affected_dates == []

    put(src, d3)
    r3 = do_sync(lake, src)
    assert r3.new_files == [f"data/2026/11/{d3}.parquet"] and r3.affected_dates == [d3]

    put(src, d2, delay=9)                         # republished file -> re-ingested, merged
    r4 = do_sync(lake, src)
    assert r4.new_files == [] and r4.changed_files == [f"data/2026/11/{d2}.parquet"]
    import polars as pl
    act = pl.read_parquet(lake / "events" / "actual" / f"service_date={d2}" / "source=pjay_live" / "part-0.parquet")
    assert act.height == 3 and act["arr_delay_min"].drop_nulls().to_list() == [9, 9]

    dry = S.sync(lake, str(src), now=NOW, log=None, published_at=None, dry_run=True)
    assert dry.ingested == []


def test_sync_bootstraps_bulk_ingested_lake(tmp_path):
    from tle.lake import update_manifest

    src, lake = tmp_path / "src", tmp_path / "lake"
    d1, d2 = date(2026, 11, 20), date(2026, 11, 21)
    put(src, d1)
    do_sync(lake, src)
    # simulate a Phase-1 bulk lake: drop the per-file record, keep the ingest entry
    m = json.loads((lake / "manifest.json").read_text())
    m.pop("files:pjay_live")
    (lake / "manifest.json").write_text(json.dumps(m))
    update_manifest(lake, "ingest:pjay_live", {"ingested_at": "2026-11-26T18:17:04+00:00"})
    put(src, d2)
    r = do_sync(lake, src)
    assert r.bootstrapped == 1 and r.new_files == [f"data/2026/11/{d2}.parquet"]


# ------------------------------------------------------------------------------- prospective dates
def test_prospective_date_selection():
    card = {"split_dates": {"train": ["2026-10-08", "2026-11-04"], "calib": ["2026-11-06", "2026-11-12"],
                            "test": ["2026-11-14", "2026-11-23"]}}
    used = P.model_used_through(card)
    assert used == date(2026, 11, 23)
    avail = [date(2026, 11, d) for d in range(20, 27)]
    # last file 26 -> complete through 24; 20..23 were used by the model
    assert P.select_dates(avail, used_through=used, last_file=date(2026, 11, 26)) == [date(2026, 11, 24)]
    assert P.select_dates(avail, used_through=used, last_file=date(2026, 11, 26),
                          scored={date(2026, 11, 24)}) == []
    assert P.select_dates(avail, used_through=used, last_file=date(2026, 11, 25)) == []
    assert P.select_dates(avail, used_through=used, last_file=date(2026, 11, 28)) == [
        date(2026, 11, 24), date(2026, 11, 25), date(2026, 11, 26)]
    assert P.select_dates(avail, used_through=used, last_file=None) == []


def test_scores_append_replaces_same_day_and_summary(tmp_path):
    import polars as pl

    def frame(d, mae_c, n=50):
        rows = []
        for m, role, off in (("champ", "champion", mae_c), ("carry_forward", "baseline", 10.0)):
            for i in range(n):
                rows.append({"service_date": d, "_row": i, "run_id": f"r{i % 5}", "horizon_bucket": "15-30",
                             "freshness": "FRESH", "r": 0.0, "q10": -20.0, "q50": off, "q90": 20.0,
                             "model": m, "role": role, "scored_at": NOW})
        return pl.DataFrame(rows)

    P.append_scores(frame(date(2026, 11, 24), 4.0), tmp_path)
    P.append_scores(frame(date(2026, 11, 24), 5.0), tmp_path)      # re-score replaces
    P.append_scores(frame(date(2026, 11, 25), 6.0), tmp_path)
    s = P.load_scores(tmp_path)
    assert s.height == 200
    assert P.scored_dates(tmp_path, "champ") == {date(2026, 11, 24), date(2026, 11, 25)}
    t = P.summarize(s)
    pooled = t["Pooled over prospective days"].filter(pl.col("model") == "champ").row(0, named=True)
    assert pooled["mae"] == pytest.approx(5.5) and pooled["vs_cf_pct"] == pytest.approx(-45.0)
    pv = P.paired_vs(s, "champ").row(0, named=True)
    assert pv["n_days"] == 2 and pv["ci_hi"] < 0


# ------------------------------------------------------------------------------- drift
def _ok_metrics(**kw):
    m = {"coverage": {t: {"coverage": 0.80, "n": 5000} for t in ("FRESH", "AGING", "STALE")},
         "mae_champion": 8.8, "mae_cf": 14.0,
         "null_rates": {"d_prev": {"train": 0.05, "now": 0.07}},
         "source_lag_h": 18.0, "quarantine_rate": 0.0003}
    m.update(kw)
    return m


def test_drift_thresholds():
    assert D.evaluate(_ok_metrics()).status == "OK"
    cov = _ok_metrics()["coverage"]
    s = D.evaluate(_ok_metrics(coverage={**cov, "STALE": {"coverage": 0.73, "n": 5000}}))
    assert s.status == "WARN" and "STALE" in s.reasons[0]
    assert D.evaluate(_ok_metrics(coverage={**cov, "FRESH": {"coverage": 0.65, "n": 5000}})).status == "FAIL"
    assert D.evaluate(_ok_metrics(coverage={**cov, "FRESH": {"coverage": 0.65, "n": 50}})).status == "OK"  # too few
    assert D.evaluate(_ok_metrics(mae_champion=11.0)).status == "WARN"       # only 21% better
    assert D.evaluate(_ok_metrics(mae_champion=15.0)).status == "FAIL"       # worse than CF
    assert D.evaluate(_ok_metrics(null_rates={"d_prev": {"train": 0.05, "now": 0.20}})).status == "WARN"
    assert D.evaluate(_ok_metrics(source_lag_h=40)).status == "WARN"
    assert D.evaluate(_ok_metrics(source_lag_h=80)).status == "FAIL"
    assert D.evaluate(_ok_metrics(quarantine_rate=0.02)).status == "WARN"
    assert D.evaluate(_ok_metrics(quarantine_rate=0.10)).status == "FAIL"
    assert D.evaluate(_ok_metrics(coverage={})).status == "WARN"


# ------------------------------------------------------------------------------- promotion gate
def _paired(ci_his):
    return [{"horizon_bucket": h, "delta": -0.1, "pct": -1.0, "ci_lo": c - 0.2, "ci_hi": c}
            for h, c in ci_his.items()]


def _cov(vals):
    return [{"freshness": t, "empirical": v} for t, v in vals.items()]


def test_gate_promote_and_reject():
    good_p = _paired({"0-15": 0.05, "15-30": -0.02, "30-60": -0.01, "60-90": 0.3})
    good_c = _cov({"FRESH": 0.80, "AGING": 0.79, "STALE": 0.78})
    d = PR.gate(good_p, good_c)
    assert d.promote and d.checks["mae"]["15-30"]["pass"]
    # CI upper bound crosses 0 at 30-60
    d = PR.gate(_paired({"15-30": -0.02, "30-60": 0.01}), good_c)
    assert not d.promote and "30-60" in d.reasons[0]
    # coverage out of band in one tier
    d = PR.gate(good_p, _cov({"FRESH": 0.80, "AGING": 0.79, "STALE": 0.72}))
    assert not d.promote and "STALE" in d.reasons[0]
    # missing tier / horizon fails closed
    assert not PR.gate(_paired({"15-30": -0.02}), good_c).promote
    assert not PR.gate(good_p, _cov({"FRESH": 0.80})).promote
    # NaN CI (single day) fails closed
    assert not PR.gate(_paired({"15-30": float("nan"), "30-60": -0.1}), good_c).promote


# ------------------------------------------------------------------------------- champion pointer
def test_champion_pointer_roundtrip(tmp_path, monkeypatch):
    models = tmp_path / "models"
    (models / "lgbm_q_v2").mkdir(parents=True)
    (models / "lgbm_q_r1").mkdir()
    monkeypatch.setenv("TLE_MODELS_ROOT", str(models))
    assert PR.champion_dir() == models / "lgbm_q_v2"          # no pointer -> fallback
    PR.write_champion(models / "lgbm_q_r1", {"why": "test"})
    ptr = PR.read_champion()
    assert ptr["model_dir"] == "models/lgbm_q_r1" and ptr["evidence"] == {"why": "test"}
    assert PR.champion_dir().resolve() == (models / "lgbm_q_r1").resolve()
    PR.write_champion(models / "lgbm_q_v2", {})
    assert PR.read_champion()["history"][-1]["model_dir"] == "models/lgbm_q_r1"


def test_lake_engine_default_reads_champion_pointer(tmp_path, monkeypatch):
    from tests.test_features import SRC, LakeBuilder
    from tests.test_serve_engine import D1, D2, populate, write_model
    from tle.features.hist import fit_hist
    from tle.models.registry import save_model_card
    from tle.serve.engine import LakeEngine

    lb = LakeBuilder()
    populate(lb)
    lake = lb.write(tmp_path / "lake")
    fit_hist(lake, SRC, (D1, D1)).save(lake / "features" / "v=2" / "_hist")
    models = tmp_path / "models"
    md = write_model(models / "tiny_champ")
    card = json.loads((md / "card.json").read_text())
    save_model_card(md, {**card, "version": "tiny_champ"})
    PR.write_champion(md, {"why": "test"}, models)
    monkeypatch.setenv("TLE_MODELS_ROOT", str(models))
    eng = LakeEngine(lake, source=SRC, days=(D1, D2), ledger_root=tmp_path / "out", log=None)
    assert eng.model_name == "tiny_champ"


# ------------------------------------------------------------------------------- daily exit codes
@pytest.mark.parametrize("status,code", [("OK", 0), ("WARN", 1), ("FAIL", 2)])
def test_daily_exit_codes(tmp_path, status, code):
    import jobs.daily as daily

    steps = {"sync": lambda c: {}, "audit": lambda c: {}, "prospective": lambda c: {"champion": "x"},
             "drift": lambda c: {"status": status, "reasons": [status]}}
    assert daily.run(["--out", str(tmp_path), "--lake", str(tmp_path / "lake")], steps=steps) == code
    st = json.loads((tmp_path / "last_status.json").read_text())
    assert st["drift"]["status"] == status and st["telegram"]["sent"] is False


def test_daily_crash_is_fail_and_dry_run_writes_nothing(tmp_path):
    import jobs.daily as daily

    def boom(c):
        raise RuntimeError("network down")

    steps = {"sync": boom, "audit": lambda c: {}, "prospective": lambda c: {"champion": "x"},
             "drift": lambda c: {"status": "OK", "reasons": []}}
    assert daily.run(["--out", str(tmp_path), "--lake", str(tmp_path / "lake")], steps=steps) == 2
    st = json.loads((tmp_path / "last_status.json").read_text())
    assert st["drift"]["status"] == "FAIL" and "sync" in st["drift"]["reasons"][0]
    out2 = tmp_path / "dry"
    assert daily.run(["--dry-run", "--out", str(out2), "--lake", str(tmp_path / "lake")],
                     steps={**steps, "sync": lambda c: {}}) == 0
    assert not (out2 / "last_status.json").exists()


def test_notify_sends_only_when_configured(tmp_path):
    from tle.ops.notify import notify

    class T:
        def __init__(self):
            self.sent = []

        def send(self, chat, text):
            self.sent.append((chat, text))

    class Ch:
        enabled = True

        def __init__(self):
            self.transport = T()

    status = {"drift": {"status": "OK", "reasons": ["fine"]}, "metrics": {}}
    r = notify(status, tmp_path, env={}, log=None)                   # real env factory: disabled
    assert r["telegram"]["sent"] is False
    ch = Ch()
    r = notify(status, tmp_path, channel=ch, env={"TLE_TELEGRAM_OPS_CHAT": "42"}, log=None)
    assert r["telegram"]["sent"] is True and ch.transport.sent[0][0] == "42"
    ch2 = Ch()
    notify(status, tmp_path, channel=ch2, env={"TLE_TELEGRAM_OPS_CHAT": "42"}, dry_run=True, log=None)
    assert ch2.transport.sent == []
