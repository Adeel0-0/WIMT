"""Champion pointer + promotion gate (card C25).

models/CHAMPION.json:  {"model_dir": "models/lgbm_q_v2", "promoted_at": ISO, "evidence": {...}}

`model_dir` is stored relative to the project root (the parent of the models/ folder), so the
pointer works from any checkout. Everything that wants "the current model" (LakeEngine default,
daily prospective scoring, retrain comparison) goes through `champion_dir()`.

Gate (`gate`): a candidate replaces the champion only if, on a holdout neither has seen,
  * paired MAE delta (candidate - champion) has a day-bootstrap CI upper bound < 0 in EVERY
    horizon bucket of GATE_HORIZONS (15-60 min: "15-30", "30-60"), and
  * the candidate's 80% window coverage is within [COV_LO, COV_HI] in EVERY freshness tier.
This module imports nothing heavy (the serving engine imports it).
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

POINTER = "CHAMPION.json"
FALLBACK = "lgbm_q_v2"
GATE_HORIZONS = ("15-30", "30-60")
COV_LO, COV_HI = 0.75, 0.85
FRESHNESS_TIERS = ("FRESH", "AGING", "STALE")


def models_root(root: str | Path | None = None) -> Path:
    """Folder holding the models (TLE_MODELS_ROOT env, else ./models)."""
    if root is not None:
        return Path(root)
    return Path(os.environ.get("TLE_MODELS_ROOT", "models"))


def _resolve(models: Path, model_dir: str) -> Path:
    p = Path(model_dir)
    if p.is_absolute():
        return p
    # stored relative to the project root (models/..); also accept a bare model name
    cand = models.parent / p
    return cand if cand.exists() or p.parts[:1] == (models.name,) else models / p


def read_champion(root: str | Path | None = None) -> dict | None:
    path = models_root(root) / POINTER
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def champion_dir(root: str | Path | None = None) -> Path:
    """Directory of the current champion: CHAMPION.json if present, else models/lgbm_q_v2."""
    models = models_root(root)
    ptr = read_champion(models)
    if ptr and ptr.get("model_dir"):
        return _resolve(models, ptr["model_dir"])
    return models / FALLBACK


def write_champion(model_dir: str | Path, evidence: dict, root: str | Path | None = None,
                   *, now: datetime | None = None) -> Path:
    """Atomically point CHAMPION.json at `model_dir`; the previous pointer is kept in `history`."""
    models = models_root(root)
    models.mkdir(parents=True, exist_ok=True)
    md = Path(model_dir)
    try:
        rel = md.resolve().relative_to(models.resolve().parent).as_posix()
    except ValueError:
        rel = md.as_posix()
    prev = read_champion(models)
    history = list((prev or {}).get("history", []))
    if prev:
        history.append({k: prev.get(k) for k in ("model_dir", "promoted_at")})
    data = {"model_dir": rel,
            "promoted_at": (now or datetime.now(UTC)).isoformat(timespec="seconds"),
            "evidence": evidence, "history": history[-20:]}
    path = models / POINTER
    tmp = path.with_name(POINTER + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
    os.replace(tmp, path)
    return path


# ------------------------------------------------------------------------------- the gate
@dataclass
class Decision:
    promote: bool
    reasons: list[str] = field(default_factory=list)
    checks: dict = field(default_factory=dict)


def gate(paired: list[dict], coverage: list[dict], *, horizons=GATE_HORIZONS,
         tiers=FRESHNESS_TIERS, cov_lo: float = COV_LO, cov_hi: float = COV_HI) -> Decision:
    """paired: rows of tle.eval.metrics.paired_improvement(base=champion, model=candidate,
    by=("horizon_bucket",)) as dicts; coverage: rows of coverage_table(candidate, by=("freshness",))
    (columns freshness, empirical). Missing horizons / tiers fail the gate."""
    reasons: list[str] = []
    checks: dict = {"mae": {}, "coverage": {}}
    by_h = {r.get("horizon_bucket"): r for r in paired}
    for h in horizons:
        r = by_h.get(h)
        if r is None:
            reasons.append(f"no paired rows for horizon {h}")
            checks["mae"][h] = None
            continue
        ok = r.get("ci_hi") is not None and r["ci_hi"] == r["ci_hi"] and r["ci_hi"] < 0
        checks["mae"][h] = {"delta": r.get("delta"), "pct": r.get("pct"), "ci_lo": r.get("ci_lo"),
                            "ci_hi": r.get("ci_hi"), "pass": bool(ok)}
        if not ok:
            reasons.append(f"horizon {h}: MAE delta CI upper {r.get('ci_hi'):+.3f} not < 0")
    by_f = {r.get("freshness"): r for r in coverage}
    for t in tiers:
        r = by_f.get(t)
        if r is None:
            reasons.append(f"no coverage rows for freshness {t}")
            checks["coverage"][t] = None
            continue
        c = r.get("empirical", r.get("coverage"))
        ok = c is not None and cov_lo <= c <= cov_hi
        checks["coverage"][t] = {"coverage": c, "pass": bool(ok)}
        if not ok:
            reasons.append(f"freshness {t}: coverage {c:.3f} outside [{cov_lo}, {cov_hi}]")
    return Decision(promote=not reasons, reasons=reasons or ["all gate checks passed"], checks=checks)
