"""Append-only forecast ledger (card C15).

Every StopForecast the engine returns is appended once (dedupe by fc_id) to an in-memory log.
`flush()` writes the not-yet-flushed rows to
    <root>/ledger/service_date=YYYY-MM-DD/part-<epoch_ms>-<n>.parquet
(new files only, never rewritten). Rows are what the rider was shown, so they can be scored
against actuals later.
"""
from __future__ import annotations

import threading
import time
from datetime import date
from pathlib import Path

import polars as pl

from tle.serve.contract import StopForecast

UTC_TS = pl.Datetime("ms", "UTC")
SCHEMA = {
    "fc_id": pl.Utf8, "run_id": pl.Utf8, "service_date": pl.Date, "seq": pl.Int16, "station": pl.Utf8,
    "issued_at": UTC_TS, "tier": pl.Utf8, "eta": UTC_TS, "lo": UTC_TS, "hi": UTC_TS,
    "carry_forward": UTC_TS, "overdue": pl.Boolean, "model": pl.Utf8, "reasons": pl.Utf8,
}


class Ledger:
    def __init__(self, root: Path | None):
        self.root = Path(root) if root is not None else None
        self._seen: set[str] = set()
        self._rows: list[dict] = []
        self._flushed = 0
        self._lock = threading.Lock()
        self._n_files = 0

    def __len__(self) -> int:
        return len(self._rows)

    def log(self, run_id: str, service_date: date, seq: int, station: str, fc: StopForecast) -> bool:
        with self._lock:
            if fc.fc_id in self._seen:
                return False
            self._seen.add(fc.fc_id)
            w = fc.window
            self._rows.append({
                "fc_id": fc.fc_id, "run_id": run_id, "service_date": service_date, "seq": seq,
                "station": station, "issued_at": fc.issued_at, "tier": fc.tier, "eta": fc.eta,
                "lo": w.lo if w else None, "hi": w.hi if w else None, "carry_forward": fc.carry_forward,
                "overdue": fc.overdue, "model": fc.model, "reasons": " | ".join(fc.reasons),
            })
            return True

    def frame(self) -> pl.DataFrame:
        with self._lock:
            return pl.DataFrame(self._rows, schema=SCHEMA)

    def flush(self) -> list[Path]:
        """Write rows logged since the last flush. Returns written files."""
        if self.root is None:
            return []
        with self._lock:
            new = self._rows[self._flushed:]
            self._flushed = len(self._rows)
        if not new:
            return []
        df = pl.DataFrame(new, schema=SCHEMA)
        out = []
        stamp = int(time.time() * 1000)
        for (sd,), part in df.partition_by("service_date", as_dict=True, maintain_order=True).items():
            d = self.root / "ledger" / f"service_date={sd.isoformat()}"
            d.mkdir(parents=True, exist_ok=True)
            self._n_files += 1
            p = d / f"part-{stamp}-{self._n_files}.parquet"
            tmp = p.with_name(p.name + ".tmp")
            part.write_parquet(tmp)
            tmp.replace(p)
            out.append(p)
        return out
