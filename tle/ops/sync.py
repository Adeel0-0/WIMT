"""Incremental sync of pjay_live daily files into the lake (card C25).

    res = sync("data/lake")              # lists HF, ingests only new/changed files

Same path as `tle ingest`: PjayAdapter.load -> validate -> merge-write -> quarantine -> run flags
-> manifest. Per-file records live in the lake manifest under key ``files:<source>``:

    {"files": {"data/2026/11/2026-11-26.parquet": {"blob_id", "size", "file_date",
                                                     "ingested_at", "rows"}}, "last_file_date"}

A file is (re)ingested when it is not recorded or its blob_id/size changed. Re-running with
nothing new is a no-op (idempotent); re-ingesting a changed file is safe because lake writes
merge by natural key.

Bootstrap: lakes ingested before this record existed (the Phase-1 bulk ingest) have no per-file
record. The first sync then marks every listed file whose file date is <= the newest service
date already in the lake as ingested ("bootstrap": true) without re-reading it. Each pjay_live
file holds runs that *finished* on its date, so a lake whose newest service date is D has
consumed every file up to D.
"""
from __future__ import annotations

import hashlib
import os
import re
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import polars as pl

from tle.lake import read_manifest, update_manifest

HF_URL = "hf://datasets/pjay-in/indian-railways-delays/data"
SOURCE = "pjay_live"
_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})\.parquet$")
_IST = timedelta(hours=5, minutes=30)


@dataclass
class RemoteFile:
    key: str              # stable record key, e.g. data/2026/11/2026-11-26.parquet
    path: str             # what the adapter reads (hf://... or a local path)
    file_date: date | None
    size: int
    blob_id: str


@dataclass
class SyncResult:
    source: str
    listed: int = 0
    new_files: list[str] = field(default_factory=list)
    changed_files: list[str] = field(default_factory=list)
    affected_dates: list[date] = field(default_factory=list)
    rows: dict = field(default_factory=dict)
    quarantined: int = 0
    quarantine_rate: float | None = None
    run_flags: int = 0
    last_file_date: date | None = None
    newest_published_at: datetime | None = None
    bootstrapped: int = 0
    dry_run: bool = False
    seconds: float = 0.0

    @property
    def ingested(self) -> list[str]:
        return self.new_files + self.changed_files

    def to_dict(self) -> dict:
        d = asdict(self)
        d["ingested"] = self.ingested
        return d


def manifest_key(source: str) -> str:
    return f"files:{source}"


def file_date_of(name: str) -> date | None:
    m = _DATE_RE.search(name)
    return date.fromisoformat(m.group(1)) if m else None


def nominal_available_at(file_date: date) -> datetime:
    """00:00 IST of file_date + 1 (when a pjay_live daily file is due), as UTC."""
    return datetime(file_date.year, file_date.month, file_date.day, tzinfo=UTC) + timedelta(days=1) - _IST


# ------------------------------------------------------------------------------- listing
def list_remote(url: str = HF_URL) -> list[RemoteFile]:
    """Parquet files under `url` (hf:// or a local dir/glob) with a content identity."""
    from tle.ingest.pjay import _list_files

    if url.startswith("hf://"):
        from huggingface_hub import HfFileSystem

        fs = HfFileSystem()
        root = url[len("hf://"):].rstrip("/")
        info = fs.glob(root + "/**/*.parquet", detail=True)
        repo = "/".join(root.split("/")[:3])           # datasets/<owner>/<name>
        out = []
        for name in sorted(info):
            d = info[name]
            key = name[len(repo) + 1:] if name.startswith(repo + "/") else name
            out.append(RemoteFile(key=key, path="hf://" + name, file_date=file_date_of(name),
                                  size=int(d.get("size") or 0), blob_id=str(d.get("blob_id") or "")))
        return out
    files, _ = _list_files(url)
    base = Path(url) if os.path.isdir(url) else None
    out = []
    for f in files:
        p = Path(f)
        data = p.read_bytes()
        key = p.relative_to(base).as_posix() if base else p.name
        out.append(RemoteFile(key=key, path=str(p), file_date=file_date_of(p.name), size=len(data),
                              blob_id=hashlib.sha256(data).hexdigest()))
    return out


def hf_published_at(rf: RemoteFile) -> datetime | None:
    """Commit time of one HF file (best effort; None offline / for local files)."""
    if not rf.path.startswith("hf://"):
        return None
    try:
        from huggingface_hub import HfApi

        parts = rf.path[len("hf://"):].split("/")
        repo = "/".join(parts[1:3])
        folder = "/".join(rf.key.split("/")[:-1])
        for x in HfApi().list_repo_tree(repo, path_in_repo=folder, repo_type="dataset", expand=True):
            if x.path == rf.key and getattr(x, "last_commit", None):
                return x.last_commit.date.astimezone(UTC)
    except Exception:  # noqa: BLE001 — lag monitor falls back to the nominal time
        return None
    return None


# ------------------------------------------------------------------------------- records
def file_records(lake: Path, source: str = SOURCE) -> dict:
    return dict((read_manifest(Path(lake)).get(manifest_key(source)) or {}).get("files") or {})


def lake_max_service_date(lake: Path, source: str = SOURCE) -> date | None:
    base = Path(lake) / "events" / "schedule_rev"
    best = None
    for d in base.glob("service_date=*"):
        if (d / f"source={source}").exists():
            try:
                v = date.fromisoformat(d.name.split("=", 1)[1])
            except ValueError:
                continue
            best = v if best is None or v > best else best
    return best


def plan(remote: list[RemoteFile], records: dict) -> tuple[list[RemoteFile], list[RemoteFile]]:
    """(new, changed) files. A record without blob_id (bootstrap) matches on presence only."""
    new, changed = [], []
    for rf in remote:
        rec = records.get(rf.key)
        if rec is None:
            new.append(rf)
        elif rec.get("blob_id") and (rec["blob_id"] != rf.blob_id or int(rec.get("size", -1)) != rf.size):
            changed.append(rf)
    return new, changed


def _bootstrap(lake: Path, source: str, remote: list[RemoteFile], records: dict,
               now: datetime) -> int:
    if records:
        return 0
    ingest = read_manifest(lake).get(f"ingest:{source}")
    upto = lake_max_service_date(lake, source)
    if not ingest or upto is None:
        return 0
    n = 0
    for rf in remote:
        if rf.file_date is not None and rf.file_date <= upto:
            records[rf.key] = {"blob_id": rf.blob_id, "size": rf.size, "file_date": str(rf.file_date),
                               "ingested_at": ingest.get("ingested_at"), "bootstrap": True,
                               "recorded_at": now.isoformat(timespec="seconds")}
            n += 1
    return n


# ------------------------------------------------------------------------------- ingest
def _merge_quarantine(lake: Path, source: str, now: datetime, quarantine: dict) -> dict:
    """write_quarantine replaces the (table, source, day) file; keep earlier rows of the same day."""
    out = {}
    for t, df in quarantine.items():
        if not df.height:
            continue
        p = (lake / "quarantine" / t / f"source={source}" / f"ingested={now.date().isoformat()}"
             / "part-0.parquet")
        if p.exists():
            try:
                df = pl.concat([pl.read_parquet(p), df], how="diagonal_relaxed").unique(maintain_order=True)
            except Exception:  # noqa: BLE001 — schema clash: keep the new rows only
                pass
        out[t] = df
    return out


def _ingest(files: list[RemoteFile], lake: Path, source: str, now: datetime, log) -> dict:
    from tle.cli import _persist
    from tle.core.schema import TABLES
    from tle.ingest.base import EventBatch
    from tle.ingest.pjay import PjayAdapter
    from tle.ingest.validate import validate

    adapter = PjayAdapter(source)
    parts = [adapter.load(rf.path, ingested_at=now) for rf in files]
    batch = EventBatch(source=source)
    for t in TABLES:
        frames = [b.frames[t] for b in parts if t in b.frames]
        if frames:
            batch.put(t, pl.concat(frames, how="vertical"))
    result = validate(batch)
    q_new = {t: df.height for t, df in result.quarantine.items()}
    result.quarantine = _merge_quarantine(lake, source, now, result.quarantine)
    summary = _persist(result, lake, now)
    dates: set[date] = set()
    for t in ("schedule_rev", "actual", "observation"):
        if t in result.clean.frames and result.clean.frames[t].height:
            dates |= set(result.clean.frames[t]["service_date"].unique().to_list())
    per_file = {}
    for rf, b in zip(files, parts):
        per_file[rf.key] = {t: int(n) for t, n in b.counts().items()}
    rows_in = {t: int(n) for t, n in batch.counts().items()}
    if log:
        log(f"[sync] ingested {len(files)} file(s): rows={rows_in} quarantined={sum(q_new.values())}")
    return {"dates": sorted(dates), "rows": rows_in, "per_file": per_file,
            "quarantined": int(sum(q_new.values())), "run_flags": int(summary["run_flags"])}


def sync(lake: str | Path = "data/lake", url: str = HF_URL, source: str = SOURCE, *,
         dry_run: bool = False, now: datetime | None = None, lister=list_remote, log=print,
         published_at=hf_published_at) -> SyncResult:
    t0 = datetime.now(UTC)
    now = now or t0
    lake = Path(lake)
    res = SyncResult(source=source, dry_run=dry_run)
    remote = lister(url)
    res.listed = len(remote)
    records = file_records(lake, source)
    res.bootstrapped = _bootstrap(lake, source, remote, records, now)
    new, changed = plan(remote, records)
    res.new_files = [rf.key for rf in new]
    res.changed_files = [rf.key for rf in changed]
    dated = [rf for rf in remote if rf.file_date is not None]
    newest = max(dated, key=lambda rf: rf.file_date) if dated else None
    res.last_file_date = newest.file_date if newest else None
    if newest is not None and published_at is not None:
        res.newest_published_at = published_at(newest)
    if log:
        log(f"[sync] listed {len(remote)} files; new={len(new)} changed={len(changed)} "
            f"bootstrapped={res.bootstrapped} last_file_date={res.last_file_date}")
    todo = new + changed
    if dry_run:
        res.affected_dates = []
        res.seconds = (datetime.now(UTC) - t0).total_seconds()
        return res
    if todo:
        out = _ingest(todo, lake, source, now, log)
        res.affected_dates = out["dates"]
        res.rows = out["rows"]
        res.quarantined = out["quarantined"]
        res.run_flags = out["run_flags"]
        n_in = sum(out["rows"].get(t, 0) for t in ("schedule_rev", "observation", "actual"))
        res.quarantine_rate = res.quarantined / n_in if n_in else None
        for rf in todo:
            records[rf.key] = {"blob_id": rf.blob_id, "size": rf.size,
                               "file_date": str(rf.file_date) if rf.file_date else None,
                               "ingested_at": now.isoformat(timespec="seconds"),
                               "rows": out["per_file"].get(rf.key, {})}
        update_manifest(lake, f"ingest:{source}", {
            "last_incremental_at": now.isoformat(timespec="seconds"),
            "last_incremental_files": [rf.key for rf in todo],
        })
    if todo or res.bootstrapped:
        update_manifest(lake, manifest_key(source), {
            "url": url, "files": records,
            "last_file_date": str(res.last_file_date) if res.last_file_date else None,
            "last_sync_at": now.isoformat(timespec="seconds"),
        })
    res.seconds = (datetime.now(UTC) - t0).total_seconds()
    return res


def last_file_date(lake: str | Path, source: str = SOURCE) -> date | None:
    """Newest file date recorded in the manifest (or inferred from the lake)."""
    rec = read_manifest(Path(lake)).get(manifest_key(source)) or {}
    if rec.get("last_file_date"):
        return date.fromisoformat(rec["last_file_date"])
    ds = [r.get("file_date") for r in (rec.get("files") or {}).values() if r.get("file_date")]
    if ds:
        return max(date.fromisoformat(d) for d in ds)
    return lake_max_service_date(Path(lake), source)
