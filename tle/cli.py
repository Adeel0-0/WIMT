"""Command line: ingest a source into the lake, and audit what's there.

    tle ingest pjay --variant pjay_live --path data/raw/pjay_live/data --lake data/lake
    tle ingest pjay --variant pjay_2025 --path hf://datasets/pjay-in/indian-railways-delays/2025-02-08_2026-02-07
    tle ingest iitkgp   --path data/raw/iitkgp_rstgcn/Indian-Railway-Network-and-Delays.zip
    tle ingest datameet --path data/raw/datameet_railways
    tle audit --source pjay_live

Every ingest runs: adapter -> validate -> write clean rows (merge) -> quarantine -> run flags
-> manifest -> audit report at {lake}/audit/{source}.md
"""
from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

import polars as pl

from tle.audit import build_audit, write_report
from tle.core.schema import TABLES
from tle.ingest.base import EventBatch
from tle.ingest.validate import ValidationResult, validate
from tle.lake import scan, update_manifest, write_batch, write_quarantine

DEFAULT_LAKE = Path("data/lake")


def _adapter(kind: str, variant: str | None):
    if kind == "pjay":
        from tle.ingest.pjay import PjayAdapter

        return PjayAdapter(variant or "pjay_live")
    if kind == "iitkgp":
        from tle.ingest.iitkgp import IitkgpAdapter

        return IitkgpAdapter()
    if kind == "datameet":
        from tle.ingest.datameet import DatameetAdapter

        return DatameetAdapter()
    raise SystemExit(f"unknown source kind {kind!r}")


def _persist(result: ValidationResult, lake: Path, now: datetime) -> dict:
    src = result.clean.source
    written = write_batch(result.clean, lake)
    quarantined = {
        t: write_quarantine(df, t, src, lake, now.date())
        for t, df in result.quarantine.items() if df.height
    }
    if result.run_flags.height:
        path = lake / "audit" / "run_flags" / f"source={src}" / f"ingested={now.date()}.parquet"
        path.parent.mkdir(parents=True, exist_ok=True)
        result.run_flags.write_parquet(path)
    return {"written": written, "quarantined": quarantined, "run_flags": result.run_flags.height}


def _chunks(a: argparse.Namespace) -> list[str | list[str]]:
    """pjay inputs can be hundreds of daily files: process them in groups to bound memory.

    Safe because each pjay file holds whole runs, and the lake merges by key."""
    if a.kind != "pjay" or not a.chunk_files:
        return [a.path]
    from tle.ingest.pjay import _list_files

    files, fs = _list_files(a.path)
    if fs is not None:
        files = ["hf://" + f for f in files]
    n = a.chunk_files
    return [files[i:i + n] for i in range(0, len(files), n)]


def _ingest_one(adapter, paths: list[str] | str, lake: Path, now: datetime):
    if isinstance(paths, str):
        batch = adapter.load(paths, ingested_at=now)
    else:
        parts = [adapter.load(p, ingested_at=now) for p in paths]
        batch = EventBatch(source=parts[0].source)
        for t in TABLES:
            frames = [b.frames[t] for b in parts if t in b.frames]
            if frames:
                batch.put(t, pl.concat(frames, how="vertical"))
    result = validate(batch)
    return batch, result, _persist(result, lake, now)


def cmd_ingest(a: argparse.Namespace) -> int:
    lake = Path(a.lake)
    now = datetime.now(UTC)
    adapter = _adapter(a.kind, a.variant)
    chunks = _chunks(a)
    totals: dict[str, int] = {}
    last_result = None
    for i, chunk in enumerate(chunks, 1):
        batch, result, summary = _ingest_one(adapter, chunk, lake, now)
        for t, n in batch.counts().items():
            totals[t] = totals.get(t, 0) + n
        last_result = result
        q = sum(summary["quarantined"].values())
        print(f"[{i}/{len(chunks)}] {batch.source}: rows={batch.counts()} quarantined={q} "
              f"run_flags={summary['run_flags']}", flush=True)
    source = last_result.clean.source
    stats = getattr(adapter, "stats", None)
    update_manifest(lake, f"ingest:{source}", {
        "path": str(a.path), "ingested_at": now.isoformat(timespec="seconds"),
        "chunks": len(chunks), "input_rows": totals, "adapter_stats": stats or {},
    })
    if len(chunks) == 1:
        report = lake / "audit" / f"{source}.md"
        write_report(build_audit(last_result), report, title=f"Ingest audit: {source}")
        print(f"audit -> {report}")
    else:
        print(f"{len(chunks)} chunks done; run `tle audit --source {source}` for the full report")
    return 0


def lake_batch(lake: Path, source: str, dates=None) -> EventBatch:
    """Rebuild an EventBatch for one source from the lake (for audits and notebooks)."""
    b = EventBatch(source=source)
    for t in TABLES:
        df = scan(lake, t, dates=dates, sources=[source]).collect()
        if df.height:
            b.put(t, df)
    return b


def cmd_audit(a: argparse.Namespace) -> int:
    lake = Path(a.lake)
    result = validate(lake_batch(lake, a.source))
    out = Path(a.out) if a.out else lake / "audit" / f"{a.source}-lake.md"
    write_report(build_audit(result), out, title=f"Lake audit: {a.source}")
    print(f"audit -> {out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="tle")
    sub = p.add_subparsers(dest="cmd", required=True)

    ing = sub.add_parser("ingest", help="load a source into the lake")
    ing.add_argument("kind", choices=["pjay", "iitkgp", "datameet"])
    ing.add_argument("--path", required=True, help="file, directory, glob or hf:// URL")
    ing.add_argument("--variant", choices=["pjay_live", "pjay_2025"])
    ing.add_argument("--lake", default=str(DEFAULT_LAKE))
    ing.add_argument("--chunk-files", type=int, default=0,
                     help="pjay only: process N files at a time (bounds memory)")
    ing.set_defaults(fn=cmd_ingest)

    au = sub.add_parser("audit", help="validate + report on what's in the lake for a source")
    au.add_argument("--source", required=True)
    au.add_argument("--lake", default=str(DEFAULT_LAKE))
    au.add_argument("--out")
    au.set_defaults(fn=cmd_audit)

    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
