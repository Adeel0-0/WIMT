"""Sync the lake and job artifacts with a private Hugging Face dataset repo (card C26).

Used by .github/workflows/daily.yml and retrain.yml, and usable by hand on a VM:

    uv run python deploy/hf_sync.py pull  --repo USER/rail-eta-lake [--lake data/lake]
    uv run python deploy/hf_sync.py stamp --lake data/lake            # snapshot sizes+mtimes
    uv run python deploy/hf_sync.py push  --repo USER/rail-eta-lake [--lake data/lake] [--message M]
    uv run python deploy/hf_sync.py push-artifacts --repo USER/rail-eta-lake --dir models --prefix _artifacts/models

Repo layout:  <lake files at the root>  +  _artifacts/models/**  +  _artifacts/reports/**
`pull` restores the lake (everything except _artifacts/) and overlays _artifacts/models onto
./models and _artifacts/reports onto ./reports when present. `push` uploads only files that are new
or changed since the last `stamp` (or `pull`), so a daily run commits a few partitions, not the lake.
Token: $HF_TOKEN (never printed). Exit 0 = ok, 3 = configuration missing.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

STAMP = ".hf_sync_stamp.json"
ART = "_artifacts"


def _snapshot(root: Path) -> dict[str, list[int]]:
    out = {}
    for p in root.rglob("*"):
        rel = p.relative_to(root).as_posix()
        # .cache/ is huggingface_hub's local_dir metadata; never upload it.
        if p.is_file() and p.name != STAMP and not rel.startswith(".cache/"):
            st = p.stat()
            out[rel] = [st.st_size, st.st_mtime_ns]
    return out


def stamp(lake: Path) -> int:
    lake.mkdir(parents=True, exist_ok=True)
    snap = _snapshot(lake)
    (lake / STAMP).write_text(json.dumps(snap), encoding="utf-8")
    print(f"stamped {len(snap)} lake files")
    return 0


def changed(lake: Path) -> list[str]:
    old = {}
    if (lake / STAMP).exists():
        old = json.loads((lake / STAMP).read_text(encoding="utf-8"))
    return sorted(k for k, v in _snapshot(lake).items() if old.get(k) != v)


def pull(repo: str, lake: Path, token: str | None) -> int:
    from huggingface_hub import snapshot_download

    lake.mkdir(parents=True, exist_ok=True)
    snapshot_download(repo_id=repo, repo_type="dataset", local_dir=str(lake), token=token,
                      ignore_patterns=[f"{ART}/*", ".gitattributes"])
    print(f"lake restored from {repo} -> {lake}")
    tmp = lake.parent / ".hf_artifacts"
    try:
        snapshot_download(repo_id=repo, repo_type="dataset", local_dir=str(tmp), token=token,
                          allow_patterns=[f"{ART}/*"])
        for name in ("models", "reports"):
            src = tmp / ART / name
            if src.is_dir():
                shutil.copytree(src, Path(name), dirs_exist_ok=True)
                print(f"overlaid {ART}/{name} -> ./{name}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return stamp(lake)


def push(repo: str, lake: Path, token: str | None, message: str) -> int:
    from huggingface_hub import HfApi

    files = changed(lake)
    if not files:
        print("no lake changes to upload")
        return 0
    print(f"uploading {len(files)} changed lake files to {repo}")
    HfApi(token=token).upload_folder(repo_id=repo, repo_type="dataset", folder_path=str(lake),
                                     allow_patterns=files, commit_message=message)
    return stamp(lake)


def push_artifacts(repo: str, src: Path, prefix: str, token: str | None, message: str,
                   ignore: list[str]) -> int:
    from huggingface_hub import HfApi

    if not src.is_dir():
        print(f"{src} does not exist; nothing to upload")
        return 0
    HfApi(token=token).upload_folder(repo_id=repo, repo_type="dataset", folder_path=str(src),
                                     path_in_repo=prefix, commit_message=message,
                                     ignore_patterns=ignore or None)
    print(f"uploaded {src} -> {repo}/{prefix}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="hf_sync")
    ap.add_argument("cmd", choices=["pull", "stamp", "push", "push-artifacts", "changed"])
    ap.add_argument("--repo", default=os.environ.get("HF_LAKE_REPO"))
    ap.add_argument("--lake", type=Path, default=Path(os.environ.get("TLE_LAKE", "data/lake")))
    ap.add_argument("--dir", type=Path, help="push-artifacts: local folder")
    ap.add_argument("--prefix", help="push-artifacts: path in repo, e.g. _artifacts/models")
    ap.add_argument("--ignore", action="append", default=[], help="push-artifacts: glob to skip")
    ap.add_argument("--message", default="rail-eta: automated sync")
    a = ap.parse_args(argv)
    token = os.environ.get("HF_TOKEN") or None
    if a.cmd == "stamp":
        return stamp(a.lake)
    if a.cmd == "changed":
        print("\n".join(changed(a.lake)))
        return 0
    if not a.repo:
        print("HF_LAKE_REPO / --repo not set", file=sys.stderr)
        return 3
    if a.cmd == "pull":
        return pull(a.repo, a.lake, token)
    if a.cmd == "push":
        return push(a.repo, a.lake, token, a.message)
    if not (a.dir and a.prefix):
        ap.error("push-artifacts needs --dir and --prefix")
    return push_artifacts(a.repo, a.dir, a.prefix, token, a.message, a.ignore)


if __name__ == "__main__":
    sys.exit(main())
