"""C29: spike label rule, relabel job, disrupted-run and archive-evidence builder flags."""
from __future__ import annotations

import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import polars as pl

from tle.core.schema import conform
from tle.features import contract as C
from tle.features.build import build_examples
from tle.ingest.base import EventBatch
from tle.ingest.validate import actual_spike_rows, apply_spike_rule, validate
from tle.lake import scan, write_batch
from tests.test_features import LakeBuilder, run_a, ts

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "jobs"))
import relabel as relabel_job  # noqa: E402

D = date(2026, 11, 20)
T0 = datetime(2026, 11, 20, 11, 50, tzinfo=timezone.utc)   # 17:20 IST


def t(m):
    return None if m is None else T0 + timedelta(minutes=m)


def actual_frame(rows, run="67256:2026-11-20", source="pjay_live"):
    """rows: (seq, sched_arr_min, arr_delay, dep_delay, arr_reported) -> act times = sched + delay."""
    out = []
    for seq, sa, ad, dd, rep in rows:
        out.append(dict(
            run_id=run, service_date=D, seq=seq, station=f"S{seq}",
            act_arr=None if ad is None or sa is None else t(sa + ad),
            act_dep=None if dd is None else t((sa or 0) + 1 + dd),
            arr_reported=rep if ad is not None else None,
            dep_reported=(rep if rep is not None else None) if dd is not None else None,
            arr_delay_min=ad, dep_delay_min=dd, source=source, label_eligible=True))
    return conform(pl.DataFrame(out), "actual")


# 67256-like: steady 3..40 min, then the terminus "arrives" 826 min late (next morning)
SPIKY = [(1, None, None, 6, True), (3, 8, 12, 11, True), (5, 18, 14, 16, True),
         (8, 34, 19, 29, True), (11, 48, 33, 33, True), (16, 74, 40, 40, True),
         (18, 155, 826, None, True)]
# genuine steadily growing delay (+50..60 min per stop, confirmed downstream)
GROWING = [(1, None, None, 0, True), (2, 30, 50, 52, True), (3, 60, 110, 112, True),
           (4, 90, 170, 172, True), (5, 120, 230, 231, True), (6, 150, 290, None, True)]


# --------------------------------------------------------------------------- spike rule
def test_spike_rule_flags_67256_pattern():
    sp = actual_spike_rows(actual_frame(SPIKY))
    assert sp.select("seq", "spike_reason").rows() == [(18, "terminal_jump")]
    assert sp["jump_in"].item() == 786


def test_spike_rule_keeps_growing_delay():
    assert actual_spike_rows(actual_frame(GROWING)).height == 0


def test_spike_up_then_down_and_inversion():
    rows = [(1, None, None, 0, True), (2, 30, 5, 5, True), (3, 60, 400, 400, True),
            (4, 90, 10, 10, True), (5, 120, 12, None, True)]
    sp = actual_spike_rows(actual_frame(rows))
    assert sp["seq"].to_list() == [3]
    assert "spike" in sp["spike_reason"].item()


def test_spike_ignores_ntes_filled_but_uses_archive_null():
    rows = [(1, None, None, 0, True), (2, 30, 5, 5, True), (3, 60, 900, None, False)]
    assert actual_spike_rows(actual_frame(rows)).height == 0         # NTES-filled ignored
    arch = [(1, None, None, 0, None), (2, 30, 5, None, None), (3, 60, 900, None, None)]
    sp = actual_spike_rows(actual_frame(arch, source="pjay_2025"))
    assert sp["seq"].to_list() == [3]


def test_apply_rule_and_validate_keep_rows():
    act = actual_frame(SPIKY)
    out, sp = apply_spike_rule(act)
    assert out.height == act.height and sp.height == 1
    assert out.filter(pl.col("seq") == 18)["label_eligible"].item() is False
    assert out.filter(pl.col("seq") != 18)["label_eligible"].all()
    b = EventBatch("pjay_live")
    b.put("actual", act)
    r = validate(b)
    assert r.clean.get("actual").height == act.height
    assert r.clean.get("actual").filter(pl.col("seq") == 18)["label_eligible"].item() is False
    assert ("67256:2026-11-20", "delay_spike") in set(r.run_flags.select("run_id", "flag").iter_rows())


# --------------------------------------------------------------------------- relabel
def test_relabel_idempotent(tmp_path):
    lake = tmp_path / "lake"
    a = actual_frame(SPIKY).with_columns(pl.lit(None, dtype=pl.Boolean).alias("label_eligible"))
    b = actual_frame(GROWING, run="12345:2026-11-20")
    write_batch(EventBatch("pjay_live", {"actual": pl.concat([a, b])}), lake)
    s1 = relabel_job.relabel(lake, "pjay_live", log=None)
    snap = scan(lake, "actual", sources=["pjay_live"]).collect().sort("run_id", "seq")
    s2 = relabel_job.relabel(lake, "pjay_live", log=None)
    again = scan(lake, "actual", sources=["pjay_live"]).collect().sort("run_id", "seq")
    assert s1["partitions_rewritten"] == 1 and s2["partitions_rewritten"] == 0
    assert s1["spike_rows"] == s2["spike_rows"] == 1
    assert snap.equals(again)
    assert snap.height == len(SPIKY) + len(GROWING)
    # seq 1 has no arrival -> not eligible; terminus spike -> not eligible; rest eligible
    elig = snap.filter(pl.col("label_eligible"))
    assert s2["eligible_after"] == elig.height == (len(SPIKY) - 2) + (len(GROWING) - 1)


# --------------------------------------------------------------------------- disrupted
def _disrupted_lake(tmp_path):
    lb = LakeBuilder()
    base = date(2026, 10, 10)
    run_a(lb, d=base, train="500")                       # completed
    rid_i = run_a(lb, d=base, train="600")               # incomplete: cut after seq 3
    lb.obs = [o for o in lb.obs if not (o["run_id"] == rid_i and o["seq"] == 4)]
    lb.act = [a for a in lb.act if not (a["run_id"] == rid_i and a["seq"] == 4)]
    lb.exception(rid_i, base, "incomplete")
    rid_c = run_a(lb, d=base, train="700")
    lb.exception(rid_c, base, "cancelled")
    return lb.write(tmp_path / "lake"), base, rid_i, rid_c


def test_disrupted_flag(tmp_path):
    lake, d, rid_i, rid_c = _disrupted_lake(tmp_path)
    off = build_examples(lake, "synth", dates=[d], hist=None)
    st = {}
    on = build_examples(lake, "synth", dates=[d], hist=None, disrupted=True, stats=st)
    assert set(off["run_id"].unique()) == {"500:2026-10-10"}
    assert set(on["run_id"].unique()) == {"500:2026-10-10", rid_i}
    assert rid_c not in set(on["run_id"])                             # cancelled stays out
    inc = on.filter(pl.col("run_id") == rid_i)
    assert inc["target_seq"].max() == 3                               # nothing past the cut
    assert st["runs_disrupted_kept"] == 1 and st["targets_dropped_after_cut"] > 0
    # completed run identical with and without the flag
    assert on.filter(pl.col("run_id") == "500:2026-10-10").equals(off)


# --------------------------------------------------------------------------- archive evidence
class _SrcBuilder(LakeBuilder):
    def write_src(self, root, source):
        b = EventBatch(source)
        b.put("schedule_rev", pl.DataFrame(self.sched))
        b.put("observation", pl.DataFrame(self.obs))
        b.put("actual", pl.DataFrame(self.act))
        write_batch(b, root)
        return root


def _two_source_lake(tmp_path):
    d = date(2026, 10, 10)
    root = tmp_path / "lake"
    for source, rep in (("pjay_2025", None), ("pjay_live", False)):
        lb = _SrcBuilder()
        stops = [("S1", None, ts(d, 10, 0)), ("S2", ts(d, 10, 30), ts(d, 10, 32)), ("S3", ts(d, 11, 0), None)]
        obs = [(1, "DEP", ts(d, 10, 5), 5, rep), (2, "ARR", ts(d, 10, 40), 10, rep)]
        acts = {2: (ts(d, 10, 40), 10, True), 3: (ts(d, 11, 15), 15, True)}
        lb.run("800", d, stops, obs, acts)
        lb.write_src(root, source)
    return root, d


def test_archive_evidence_null_reported_only(tmp_path):
    root, d = _two_source_lake(tmp_path)
    arch_off = build_examples(root, "pjay_2025", dates=[d], hist=None)
    arch_on = build_examples(root, "pjay_2025", dates=[d], hist=None, archive_evidence=True)
    live_on = build_examples(root, "pjay_live", dates=[d], hist=None, archive_evidence=True)
    assert arch_off.height == 0
    assert arch_on.height > 0 and set(arch_on["issue_seq"]) == {1, 2}
    assert live_on.height == 0                 # reported == False is never evidence


# --------------------------------------------------------------------------- v2 unchanged
def test_default_flags_unchanged(tmp_path):
    lb = LakeBuilder()
    run_a(lb)
    rid = run_a(lb, train="400")
    lb.exception(rid, date(2026, 10, 10), "partially_cancelled")
    lake = lb.write(tmp_path / "lake")
    kw = dict(dates=[date(2026, 10, 10)], hist=None, age_max_min=C.AGE_MAX_MIN, fresh_share=C.FRESH_SHARE)
    a = build_examples(lake, "synth", **kw)
    b = build_examples(lake, "synth", disrupted=False, archive_evidence=False, **kw)
    c = build_examples(lake, "synth", archive_evidence=True, **kw)   # non-archive source: no-op
    assert a.equals(b) and a.equals(c)
    assert rid not in set(a["run_id"])
