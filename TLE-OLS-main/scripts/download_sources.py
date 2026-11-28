# /// script
# requires-python = ">=3.11"
# dependencies = ["huggingface_hub>=0.25"]
# ///
"""Download Indian rail data sources into data/raw/<source>/ and record a manifest.

Usage:
    uv run scripts/download_sources.py --tier core          # ~0.5 GB
    uv run scripts/download_sources.py --tier large         # several GB more
    uv run scripts/download_sources.py --only pjay_live     # daily re-sync (incremental)
    uv run scripts/download_sources.py --tier core --dry-run

Downloaded files are treated as untrusted data: nothing is extracted or executed here.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
MANIFEST = ROOT / "data" / "manifest.json"
UA = "tle-eta-research/0.1 (student research prototype)"

# id -> spec. kind: "hf" (Hugging Face dataset snapshot) or "url" (single files).
SOURCES: dict[str, dict] = {
    "pjay_live": {
        "tier": "core", "kind": "hf", "repo": "pjay-in/indian-railways-delays",
        "allow": ["data/**", "README.md"],
        "license": "CC-BY-4.0 (compilation; NTES upstream rights unconfirmed)",
        "note": "NTES, collected after each run. Grows daily -> re-run --only pjay_live.",
    },
    "pjay_2025": {
        "tier": "core", "kind": "hf", "repo": "pjay-in/indian-railways-delays",
        "allow": ["2025-02-08_2026-02-07/**", "README.md"],
        "license": "CC-BY-4.0 (derived from MIT Kaggle dataset by rxydenxd)",
        "note": "Reconstructed actuals; completed runs only; filtered.",
    },
    "iitkgp_rstgcn": {
        "tier": "core", "kind": "url",
        "files": {"Indian-Railway-Network-and-Delays.zip":
                  ["https://github.com/KoyenaChowdhury/RSTGCN/raw/main/Indian-Railway-Network-and-Delays.zip"]},
        "license": "CC-BY-SA-4.0 per datahubkgp.org; GitHub states none -> confirm with authors",
        "note": "Sep 2024 stop events + network edges + station zones.",
    },
    "datameet_railways": {
        "tier": "core", "kind": "url",
        "files": {name: [f"https://raw.githubusercontent.com/datameet/railways/{br}/{name}"
                         for br in ("master", "main")]
                  for name in ("stations.json", "trains.json", "schedules.json", "README.md")},
        "license": "CC0",
        "note": "Station GeoJSON, route LineStrings, schedules (~2016).",
    },
    "yadav_runs": {
        "tier": "large", "kind": "hf", "repo": "yadavsaurabh/indian-railways-runs",
        "allow": None,
        "license": "GPL-3.0 (provenance undocumented -> ask author before training)",
        "note": "One CSV per train; platform, lat/lng, reported_at. Several GB.",
    },
    "osm_india": {
        "tier": "large", "kind": "url",
        "files": {"india-latest.osm.pbf": ["https://download.geofabrik.de/asia/india-latest.osm.pbf"]},
        "license": "ODbL-1.0 (attribution: (c) OpenStreetMap contributors)",
        "note": "Track geometry and junctions. ~1.5 GB.",
    },
}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch_url(urls: list[str], dest: Path) -> str:
    """Try each mirror URL in order; stream to a .part file, then rename."""
    last_err: Exception | None = None
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            tmp = dest.with_suffix(dest.suffix + ".part")
            with urllib.request.urlopen(req, timeout=60) as r, tmp.open("wb") as out:
                shutil.copyfileobj(r, out, length=1 << 20)
            tmp.replace(dest)
            return url
        except Exception as e:  # try next mirror
            last_err = e
    raise RuntimeError(f"all mirrors failed for {dest.name}: {last_err}")


def download(sid: str, spec: dict, dry: bool) -> dict:
    out = RAW / sid
    print(f"\n== {sid} [{spec['tier']}] -> {out}\n   license: {spec['license']}")
    if dry:
        return {}
    out.mkdir(parents=True, exist_ok=True)
    origin: object
    if spec["kind"] == "hf":
        from huggingface_hub import snapshot_download  # incremental: skips files already present
        snapshot_download(repo_id=spec["repo"], repo_type="dataset", local_dir=out,
                          allow_patterns=spec["allow"], max_workers=8)
        origin = f"hf://datasets/{spec['repo']}"
    else:
        origin = {}
        for name, urls in spec["files"].items():
            dest = out / name
            if dest.exists():
                print(f"   skip (exists) {name}")
                continue
            origin[name] = fetch_url(urls, dest)
            print(f"   ok {name}")
    files = [p for p in out.rglob("*") if p.is_file() and ".cache" not in p.parts]
    return {
        "source": sid, "origin": origin, "license": spec["license"], "note": spec["note"],
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "n_files": len(files), "bytes": sum(p.stat().st_size for p in files),
        "sha256": {str(p.relative_to(out)): sha256(p) for p in files if p.stat().st_size < 2 << 30}
        if spec["kind"] == "url" else "hf-revision-tracked",
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--tier", choices=["core", "large", "all"])
    g.add_argument("--only", nargs="+", choices=list(SOURCES))
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    ids = a.only or [s for s, v in SOURCES.items() if a.tier == "all" or v["tier"] == a.tier]
    manifest = json.loads(MANIFEST.read_text()) if MANIFEST.exists() else {}
    failed = []
    for sid in ids:
        try:
            entry = download(sid, SOURCES[sid], a.dry_run)
            if entry:
                manifest[sid] = entry
                print(f"   {entry['n_files']} files, {entry['bytes'] / 1e6:.1f} MB")
        except Exception as e:
            failed.append(sid)
            print(f"   FAILED: {e}", file=sys.stderr)
    if not a.dry_run:
        MANIFEST.parent.mkdir(parents=True, exist_ok=True)
        MANIFEST.write_text(json.dumps(manifest, indent=2))
    print(f"\nDone. failed={failed or 'none'}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
