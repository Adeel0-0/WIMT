"""C29: recompute `actual.label_eligible` in the lake for one source.

    PYTHONIOENCODING=utf-8 uv run --no-sync python jobs/relabel.py --source pjay_live

label_eligible = tle.ingest.labels.label_eligible_expr()  (current label policy)
                 AND NOT tle.ingest.validate spike rule   (delay_spike / terminal_jump / time_inversion)

Per service_date partition (a run lives in exactly one partition = its origin date, so the
run-level spike rule sees whole runs). Only partitions whose labels change are rewritten,
through tle.lake.write_batch (merge on run_id, seq: every row is replaced by itself with the
new flag), so a rerun is a no-op. Flagged arrivals are saved to
<lake>/audit/spikes/source=<src>/spikes.parquet for the data-fixes report.
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import polars as pl

from tle.ingest.base import EventBatch
from tle.ingest.labels import label_eligible_expr
from tle.ingest.validate import apply_spike_rule
from tle.lake import scan, write_batch
from tle.lake.reader import list_files


def _dates(lake: Path, source: str) -> list:
    out = []
    for f in list_files(lake, "actual", sources=[source]):
        out.append(f.parent.parent.name.split("=", 1)[1])
    from datetime import date
    return sorted({date.fromisoformat(d) for d in out})


def relabel_frame(act: pl.DataFrame) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Recompute label_eligible on a canonical actual frame. Returns (actual, spikes)."""
    act = act.with_columns(label_eligible_expr().alias("label_eligible"))
    return apply_spike_rule(act)


def relabel(lake: Path, source: str, *, dry_run: bool = False, log=print) -> dict:
    lake = Path(lake)
    t0 = time.time()
    st = {"source": source, "partitions": 0, "partitions_rewritten": 0, "rows": 0,
          "eligible_before": 0, "eligible_after": 0, "spike_rows": 0, "spike_reasons": {}}
    spikes_all = []
    for d in _dates(lake, source):
        act = scan(lake, "actual", dates=[d], sources=[source]).collect()
        before = act["label_eligible"].fill_null(False)
        new, sp = relabel_frame(act)
        after = new["label_eligible"].fill_null(False)
        st["partitions"] += 1
        st["rows"] += act.height
        st["eligible_before"] += int(before.sum())
        st["eligible_after"] += int(after.sum())
        st["spike_rows"] += sp.height
        for r, n in sp.group_by("spike_reason").len().iter_rows():
            st["spike_reasons"][r] = st["spike_reasons"].get(r, 0) + n
        if sp.height:
            spikes_all.append(sp.with_columns(pl.lit(d).alias("service_date")))
        changed = not before.equals(after) or act["label_eligible"].null_count() > 0
        if changed and not dry_run:
            write_batch(EventBatch(source=source, frames={"actual": new}), lake)
            st["partitions_rewritten"] += 1
    if spikes_all and not dry_run:
        p = lake / "audit" / "spikes" / f"source={source}" / "spikes.parquet"
        p.parent.mkdir(parents=True, exist_ok=True)
        pl.concat(spikes_all).write_parquet(p)
    st["seconds"] = round(time.time() - t0, 1)
    if log:
        log(json.dumps(st, indent=1, default=str))
    return st


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--lake", default="data/lake")
    p.add_argument("--source", required=True)
    p.add_argument("--dry-run", action="store_true")
    a = p.parse_args(argv)
    relabel(Path(a.lake), a.source, dry_run=a.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
