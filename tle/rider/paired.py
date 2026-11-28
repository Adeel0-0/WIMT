"""Paired transfer history + historical departure delays (card C19).

Computed once from the lake's `actual` table on the model's TRAINING days only
(models/lgbm_q_v2/card.json split_dates.train), so nothing from the replay/test window leaks
into what a rider is told. Only station-reported times are used:
  * inbound arrival  = act_arr where label_eligible (reported arrival) is True
  * outbound departure = act_dep where dep_reported is True

    ph = PairedHistory.build("data/lake", "pjay_live", (date(2026, 10, 8), date(2026, 11, 4)))
    ph.dep_quantiles("12711", "BZA")                       -> DepQuantiles | None
    ph.paired("12704", "12711", "BZA", day_offset=0, walk_min=10)  -> PairedOutcome | None

Pairing rule: a past day pairs the inbound run of service_date d with the outbound run of
service_date d + day_offset, where day_offset is today's (outbound.service_date -
inbound.service_date). Success = act_dep_out - act_arr_in - walk >= 0 (contract rule).

Cache: <lake>/ref/paired/{times,dep_q}_<source>_<lo>_<hi>.parquet. Everything returns None
when the lake has no `actual` data (e.g. FakeEngine tests).
"""
from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import polars as pl

from tle.lake import scan

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CARD = ROOT / "models" / "lgbm_q_v2" / "card.json"
MIN_Q_N = 7          # departures needed before quantiles are used
MIN_PAIRED_N = 10    # paired days needed before a success rate is shown


@dataclass(frozen=True)
class DepQuantiles:
    p10: float
    p90: float
    n: int


@dataclass(frozen=True)
class PairedOutcome:
    n: int
    successes: int
    rate: float
    margins: tuple[float, ...]    # observed slack (min) per paired day, after walking


def training_dates(card_path: Path | str = DEFAULT_CARD) -> tuple[date, date] | None:
    try:
        card = json.loads(Path(card_path).read_text(encoding="utf-8"))
        lo, hi = card["split_dates"]["train"]
        return date.fromisoformat(lo), date.fromisoformat(hi)
    except (OSError, KeyError, ValueError):
        return None


class PairedHistory:
    def __init__(self, times: pl.DataFrame, dep_q: pl.DataFrame, train_dates: tuple[date, date]):
        self.times = times          # train_no, service_date, station, act_arr, act_dep
        self.train_dates = train_dates
        self._q = {(t, s): DepQuantiles(float(a), float(b), int(n))
                   for t, s, a, b, n in dep_q.select("train_no", "station", "p10", "p90", "n").iter_rows()}

    # ------------------------------------------------------------------ build / cache
    @classmethod
    def build(cls, lake: Path | str, source: str, train_dates: tuple[date, date],
              cache: bool = True, refresh: bool = False) -> PairedHistory | None:
        lake = Path(lake)
        tag = f"{source}_{train_dates[0].isoformat()}_{train_dates[1].isoformat()}"
        cdir = lake / "ref" / "paired"
        f_times, f_q = cdir / f"times_{tag}.parquet", cdir / f"dep_q_{tag}.parquet"
        if cache and not refresh and f_times.exists() and f_q.exists():
            return cls(pl.read_parquet(f_times), pl.read_parquet(f_q), train_dates)
        act = scan(lake, "actual", dates=train_dates, sources=[source])
        times = (
            act.select(
                pl.col("run_id").str.split(":").list.first().alias("train_no"),
                "service_date", "station", "seq",
                pl.when(pl.col("label_eligible").fill_null(False)).then(pl.col("act_arr")).alias("act_arr"),
                pl.when(pl.col("dep_reported").fill_null(False)).then(pl.col("act_dep")).alias("act_dep"),
                pl.when(pl.col("dep_reported").fill_null(False)).then(pl.col("dep_delay_min"))
                  .cast(pl.Float64).alias("dep_delay"),
            )
            .filter(pl.col("act_arr").is_not_null() | pl.col("act_dep").is_not_null())
            .sort("train_no", "service_date", "seq")
            .unique(["train_no", "service_date", "station"], keep="first", maintain_order=True)
            .collect()
        )
        if times.height == 0:
            return None
        dep_q = (
            times.filter(pl.col("dep_delay").is_not_null())
            .group_by("train_no", "station")
            .agg(pl.col("dep_delay").quantile(0.1, "linear").alias("p10"),
                 pl.col("dep_delay").quantile(0.9, "linear").alias("p90"),
                 pl.len().cast(pl.Int32).alias("n"))
            .filter(pl.col("n") >= MIN_Q_N)
            .sort("train_no", "station")
        )
        times = times.select("train_no", "service_date", "station", "act_arr", "act_dep").sort("station", "train_no")
        if cache:
            cdir.mkdir(parents=True, exist_ok=True)
            for df, f in ((times, f_times), (dep_q, f_q)):
                tmp = f.with_suffix(".tmp")
                df.write_parquet(tmp)
                tmp.replace(f)
        return cls(times, dep_q, train_dates)

    # ------------------------------------------------------------------ queries
    def dep_quantiles(self, train_no: str, station: str) -> DepQuantiles | None:
        return self._q.get((str(train_no), station))

    def paired(self, in_train: str, out_train: str, station: str, day_offset: int,
               walk_min: float) -> PairedOutcome | None:
        """Past days where both trains served `station` with reported times; None if < MIN_PAIRED_N."""
        t = self.times.filter((pl.col("station") == station)
                              & pl.col("train_no").is_in([str(in_train), str(out_train)]))
        a = t.filter((pl.col("train_no") == str(in_train)) & pl.col("act_arr").is_not_null()) \
             .select((pl.col("service_date") + pl.duration(days=day_offset)).alias("d_out"), "act_arr")
        b = t.filter((pl.col("train_no") == str(out_train)) & pl.col("act_dep").is_not_null()) \
             .select(pl.col("service_date").alias("d_out"), "act_dep")
        j = a.join(b, on="d_out", how="inner")
        if j.height < MIN_PAIRED_N:
            return None
        m = ((pl.col("act_dep") - pl.col("act_arr")).dt.total_seconds() / 60.0 - walk_min)
        margins = j.select(m.alias("m"))["m"].to_list()
        ok = sum(1 for x in margins if x >= 0)
        return PairedOutcome(n=len(margins), successes=ok, rate=ok / len(margins),
                             margins=tuple(round(x, 1) for x in margins))


# ---------------------------------------------------------------------- per-engine singleton
_CACHE: dict[tuple, PairedHistory | None] = {}
_LOCK = threading.Lock()


def for_engine(engine) -> PairedHistory | None:
    """PairedHistory for a lake-backed engine (has .lake and .source); None otherwise."""
    lake, source = getattr(engine, "lake", None), getattr(engine, "source", None)
    if lake is None or source is None:
        return None
    td = training_dates()
    if td is None:
        return None
    key = (str(Path(lake).resolve()), source, td)
    with _LOCK:
        if key not in _CACHE:
            try:
                _CACHE[key] = PairedHistory.build(lake, source, td)
            except Exception:   # noqa: BLE001 — history is optional; never break assessment
                _CACHE[key] = None
        return _CACHE[key]


def day_offset(in_service_date: date, out_service_date: date) -> int:
    return (out_service_date - in_service_date) // timedelta(days=1)
