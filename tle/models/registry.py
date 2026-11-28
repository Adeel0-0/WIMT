"""Model card: card.json next to the model files (version, data versions, features, splits, metrics)."""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path

CARD_FILE = "card.json"
REQUIRED = ("version",)


def _default(o):
    if isinstance(o, (date, datetime)):
        return o.isoformat()
    if hasattr(o, "item"):          # numpy scalar
        return o.item()
    if isinstance(o, (set, tuple)):
        return list(o)
    raise TypeError(f"not JSON serialisable: {type(o).__name__}")


def save_model_card(dir: str | Path, card: dict) -> Path:
    missing = [k for k in REQUIRED if k not in card]
    if missing:
        raise ValueError(f"model card missing keys: {missing}")
    p = Path(dir)
    p.mkdir(parents=True, exist_ok=True)
    out = {"created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **card}
    (p / CARD_FILE).write_text(json.dumps(out, indent=2, default=_default), encoding="utf-8")
    return p / CARD_FILE


def load_model_card(dir: str | Path) -> dict:
    return json.loads((Path(dir) / CARD_FILE).read_text(encoding="utf-8"))
