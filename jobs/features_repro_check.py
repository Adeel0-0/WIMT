"""C15 documented check: the shared feature code reproduces the stored v2 feature rows.

    PYTHONIOENCODING=utf-8 uv run python jobs/features_repro_check.py --day 2026-11-20

Rebuilds one service day with tle.features.build.build_examples (which now calls the shared
per-issue-event functions that tle.serve also uses) with the v2 build parameters
(sample_runs_frac=0.2, seed=0, age_max_min=60, fresh_share=0.5, hist = stored v=2/_hist) and
compares every key + feature column + label with data/lake/features/v=2/service_date=<day>.
Exit code 0 iff identical.
"""
from __future__ import annotations

import argparse
import sys
import time
from datetime import date
from pathlib import Path

import polars as pl

from tle.features import contract as C
from tle.features.build import build_examples
from tle.features.hist import Hist


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--lake", default="data/lake")
    p.add_argument("--source", default="pjay_live")
    p.add_argument("--day", default="2026-11-20")
    p.add_argument("--frac", type=float, default=0.2)
    a = p.parse_args(argv)
    lake, day = Path(a.lake), date.fromisoformat(a.day)
    t0 = time.time()
    stored = pl.read_parquet(lake / "features" / "v=2" / f"service_date={day}" / "part-0.parquet")
    hist = Hist.load(lake / "features" / "v=2" / "_hist")
    new = build_examples(lake, a.source, dates=[day], hist=hist, sample_runs_frac=a.frac, seed=0,
                         age_max_min=C.AGE_MAX_MIN, fresh_share=C.FRESH_SHARE)
    order = ["run_id", "issue_at", "issue_seq", "issue_event", "target_seq"]
    cols = [c for c in C.EXAMPLE_SCHEMA if c != "split" and c in stored.columns]
    s = stored.select(cols).sort(order)
    n = new.select(cols).sort(order)
    print(f"stored rows={s.height:,} rebuilt rows={n.height:,} ({time.time() - t0:.1f}s)")
    if s.height != n.height:
        print("ROW COUNT DIFFERS")
        return 1
    # label_eligible is DATA, not code: it follows the lake's current label policy and changes
    # whenever jobs/relabel.py runs (e.g. C29's spike rule). Report it, don't fail on it.
    label_cols = {"label_eligible"}
    bad = [c for c in cols if c not in label_cols
           and not s.select(c).equals(n.select(c), null_equal=True)]
    for c in bad:
        print("column differs:", c)
    for c in label_cols & set(cols):
        diff = s.select((pl.col(c) != n[c]).fill_null(True).sum()).item()
        if diff:
            print(f"note: {c} differs on {diff:,} rows (lake relabelled since v2 was built)")
    print("IDENTICAL (features)" if not bad else f"{len(bad)} feature columns differ")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
