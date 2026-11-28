"""Drift / health monitors for the daily pipeline (card C25).

Checks (status OK < WARN < FAIL; the worst check wins):
  coverage      champion 80%-window coverage per freshness tier on the newest scored day:
                WARN outside [0.75, 0.85], FAIL outside [0.70, 0.90]   (tiers with n < MIN_N: info)
  mae_vs_cf     improvement = 1 - MAE(champion) / MAE(carry_forward):
                WARN if < 25%, FAIL if < 0 (worse than carry-forward)
  null_rates    feature null share vs the training split: WARN if any moves > 10 points
  source_lag    hours since the newest pjay_live file was published (commit time, else its
                nominal 00:00 IST due time): WARN > 36 h, FAIL > 72 h
  quarantine    share of ingested rows quarantined in this sync: WARN > 1%, FAIL > 5%
`evaluate` is pure (thresholds + numbers in, status out); `collect` gathers the numbers.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl

from tle.features import contract as C

ORDER = {"OK": 0, "WARN": 1, "FAIL": 2}
THRESHOLDS = {
    "coverage_warn": (0.75, 0.85), "coverage_fail": (0.70, 0.90), "min_n": 200,
    "mae_improvement_warn": 0.25, "mae_improvement_fail": 0.0,
    "null_shift_warn": 0.10,
    "source_lag_warn_h": 36.0, "source_lag_fail_h": 72.0,
    "quarantine_warn": 0.01, "quarantine_fail": 0.05,
}
NULL_FEATURES = [c for c in C.OWN_FEATURES_V2]


@dataclass
class DriftStatus:
    status: str = "OK"
    reasons: list[str] = field(default_factory=list)
    checks: dict = field(default_factory=dict)

    def bump(self, level: str, reason: str) -> None:
        if ORDER[level] > ORDER[self.status]:
            self.status = level
        if level != "OK":
            self.reasons.append(f"{level}: {reason}")

    def to_dict(self) -> dict:
        return asdict(self)


def evaluate(m: dict, th: dict | None = None) -> DriftStatus:
    """m keys (all optional): coverage {tier: {"coverage", "n"}}, mae_champion, mae_cf,
    null_rates {feature: {"train", "now"}}, source_lag_h, quarantine_rate."""
    th = {**THRESHOLDS, **(th or {})}
    s = DriftStatus()
    cov = m.get("coverage") or {}
    s.checks["coverage"] = {}
    if not cov:
        s.bump("WARN", "no prospective coverage available")
    for tier, v in sorted(cov.items()):
        c, n = v.get("coverage"), v.get("n", 0)
        lvl = "OK"
        if c is None or n < th["min_n"]:
            lvl = "OK"
        elif not th["coverage_fail"][0] <= c <= th["coverage_fail"][1]:
            lvl = "FAIL"
        elif not th["coverage_warn"][0] <= c <= th["coverage_warn"][1]:
            lvl = "WARN"
        s.checks["coverage"][tier] = {"coverage": c, "n": n, "level": lvl}
        if lvl != "OK":
            s.bump(lvl, f"coverage {tier} {c:.1%} (n={n:,}) outside "
                        f"{th['coverage_warn'] if lvl == 'WARN' else th['coverage_fail']}")
    mc, mb = m.get("mae_champion"), m.get("mae_cf")
    if mc is not None and mb:
        imp = 1 - mc / mb
        lvl = "FAIL" if imp < th["mae_improvement_fail"] else "WARN" if imp < th["mae_improvement_warn"] else "OK"
        s.checks["mae_vs_cf"] = {"mae_champion": mc, "mae_cf": mb, "improvement": imp, "level": lvl}
        if lvl != "OK":
            s.bump(lvl, f"MAE improvement vs carry-forward {imp:.1%} (< {th['mae_improvement_warn']:.0%})")
    nr = m.get("null_rates") or {}
    moved = {}
    for f, v in nr.items():
        if v.get("train") is None or v.get("now") is None:
            continue
        d = v["now"] - v["train"]
        if abs(d) > th["null_shift_warn"]:
            moved[f] = round(d, 4)
    s.checks["null_rates"] = {"moved": moved, "n_features": len(nr), "level": "WARN" if moved else "OK"}
    if moved:
        s.bump("WARN", f"feature null share moved > {th['null_shift_warn']:.0%}: {moved}")
    lag = m.get("source_lag_h")
    if lag is not None:
        lvl = "FAIL" if lag > th["source_lag_fail_h"] else "WARN" if lag > th["source_lag_warn_h"] else "OK"
        s.checks["source_lag"] = {"hours": lag, "level": lvl}
        if lvl != "OK":
            s.bump(lvl, f"newest source file is {lag:.1f} h old")
    q = m.get("quarantine_rate")
    if q is not None:
        lvl = "FAIL" if q > th["quarantine_fail"] else "WARN" if q > th["quarantine_warn"] else "OK"
        s.checks["quarantine"] = {"rate": q, "level": lvl}
        if lvl != "OK":
            s.bump(lvl, f"quarantine rate {q:.2%}")
    if not s.reasons:
        s.reasons = ["all monitors within thresholds"]
    return s


# ------------------------------------------------------------------------------- collection
def null_rates(lf: pl.LazyFrame, features=NULL_FEATURES) -> dict[str, float]:
    have = set(lf.collect_schema().names())
    cols = [f for f in features if f in have]
    row = lf.select(pl.len().alias("_n"), *[pl.col(c).null_count().alias(c) for c in cols]).collect().row(0, named=True)
    n = row.pop("_n") or 1
    return {c: row[c] / n for c in cols}


def train_null_rates(lake: Path, version: str, cache: Path) -> dict[str, float]:
    """Null shares of the training split (cached; the training split is frozen)."""
    if cache.exists():
        d = json.loads(cache.read_text(encoding="utf-8"))
        if d.get("version") == version:
            return d["rates"]
    from tle.features.build import load_examples

    rates = null_rates(load_examples(lake, version=version, splits=["train"]))
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"version": version, "rates": rates}, indent=1), encoding="utf-8")
    return rates


def coverage_by_freshness(scores: pl.DataFrame, model: str) -> dict:
    t = (scores.filter(pl.col("model") == model)
         .group_by("freshness").agg(pl.len().alias("n"),
                                    ((pl.col("q10") <= pl.col("r")) & (pl.col("r") <= pl.col("q90"))).mean().alias("coverage")))
    return {r["freshness"]: {"coverage": r["coverage"], "n": r["n"]} for r in t.to_dicts()}


def mae(scores: pl.DataFrame, model: str) -> float | None:
    s = scores.filter(pl.col("model") == model)
    return float((s["q50"] - s["r"]).abs().mean()) if s.height else None


def collect(*, scores: pl.DataFrame | None, champion: str, lake: Path, train_version: str = "2",
            prospective_version: str = "2p", cache: Path | None = None, sync=None,
            last_file: date | None = None, now: datetime | None = None) -> dict:
    """Numbers for `evaluate` from the newest scored day + the sync result."""
    from tle.ops.sync import nominal_available_at

    now = now or datetime.now(UTC)
    m: dict = {}
    champ = None
    if scores is not None and scores.height:
        champ = scores.filter((pl.col("role") == "champion") & (pl.col("model") == champion))
    if champ is not None and champ.height:
        day = champ["service_date"].max()
        sd = scores.filter(pl.col("service_date") == day)
        m["day"] = str(day)
        m["coverage"] = coverage_by_freshness(sd, champion)
        m["mae_champion"] = mae(sd, champion)
        m["mae_cf"] = mae(sd, "carry_forward")
        fdir = Path(lake) / "features" / f"v={prospective_version}" / f"service_date={day}" / "part-0.parquet"
        if fdir.exists():
            now_r = null_rates(pl.scan_parquet(fdir))
            tr = train_null_rates(Path(lake), train_version,
                                  cache or Path("reports/prospective/train_null_rates.json"))
            m["null_rates"] = {f: {"train": tr.get(f), "now": now_r.get(f)} for f in now_r}
    pub = getattr(sync, "newest_published_at", None) if sync is not None else None
    lf = getattr(sync, "last_file_date", None) if sync is not None else None
    lf = lf or last_file
    if pub is None and lf is not None:
        pub = nominal_available_at(lf)
    if pub is not None:
        m["source_lag_h"] = round((now - pub).total_seconds() / 3600, 2)
        m["newest_published_at"] = pub.isoformat(timespec="seconds")
    if sync is not None and getattr(sync, "quarantine_rate", None) is not None:
        m["quarantine_rate"] = sync.quarantine_rate
    return m
