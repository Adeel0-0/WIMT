"""Lake manifest: a small JSON file recording what was ingested and when."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

MANIFEST = "manifest.json"


def read_manifest(root: Path) -> dict:
    path = Path(root) / MANIFEST
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def update_manifest(root: Path, key: str, entry: dict) -> dict:
    """Shallow-merge `entry` into manifest[key], stamp `updated_at` (UTC ISO), write atomically.

    Returns the merged entry. Not safe against concurrent writers (last writer wins).
    """
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    data = read_manifest(root)
    merged = dict(data.get(key) or {})
    merged.update(entry)
    merged["updated_at"] = datetime.now(timezone.utc).isoformat()
    data[key] = merged
    path = root / MANIFEST
    tmp = path.with_name(MANIFEST + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True, default=str), encoding="utf-8")
    os.replace(tmp, path)
    return merged
