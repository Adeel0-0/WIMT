"""Historical priors (hist_* features), fit on TRAIN service dates only.

Source rows: `actual` rows with label_eligible == True on the given train dates, for runs
with no exception row (same v1 rule as the example builder). Three small frames:

  ts_arr  (train_no, station) -> median arr_delay_min, count     -> hist_target_delay_med, hist_n
  ts_any  (train_no, station) -> median coalesce(arr, dep) delay -> hist_issue_delay_med
  st_arr  station             -> median arr_delay_min (all trains) -> hist_station_delay_med

Arrival delay = arr_delay_min, falling back to (act_arr - sched_arr) minutes when null
(same as the label). Issue stations may be origin-like stops with only a departure, so
the issue prior uses the arrival delay if known else the departure delay.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

import polars as pl

from tle.lake import scan

_FILES = ("ts_arr", "ts_any", "st_arr")


@dataclass
class Hist:
    ts_arr: pl.DataFrame   # train_no, station, hist_target_delay_med, hist_n
    ts_any: pl.DataFrame   # train_no, station, hist_issue_delay_med
    st_arr: pl.DataFrame   # station, hist_station_delay_med
    train_dates: tuple[date, date] | None = None

    def join(self, ex: pl.DataFrame) -> pl.DataFrame:
        """Fill the hist_* columns of an example frame (existing hist_* are replaced)."""
        ex = ex.drop([c for c in ex.columns if c.startswith("hist_")])
        ex = (
            ex.join(
                self.ts_arr.rename({"station": "target_station"}),
                on=["train_no", "target_station"], how="left",
            )
            .join(
                self.ts_any.rename({"station": "issue_station"}),
                on=["train_no", "issue_station"], how="left",
            )
            .join(self.st_arr.rename({"station": "target_station"}), on="target_station", how="left")
        )
        return ex.with_columns(
            (pl.col("hist_target_delay_med") - pl.col("hist_issue_delay_med"))
            .cast(pl.Float32).alias("hist_delta_med"),
            pl.col("hist_n").fill_null(0).cast(pl.Int32),
        )

    def save(self, path: Path) -> None:
        path = Path(path)
        path.mkdir(parents=True, exist_ok=True)
        for name in _FILES:
            getattr(self, name).write_parquet(path / f"{name}.parquet")

    @classmethod
    def load(cls, path: Path) -> Hist:
        path = Path(path)
        return cls(**{name: pl.read_parquet(path / f"{name}.parquet") for name in _FILES})


def _dates_arg(train_dates):
    if isinstance(train_dates, tuple):
        return train_dates
    return list(train_dates)


def fit_hist(lake: Path, source: str, train_dates) -> Hist:
    """Fit priors from label-eligible actuals on `train_dates` ((lo, hi) tuple or list)."""
    dates = _dates_arg(train_dates)
    src = [source]
    bad = scan(lake, "exception", dates=dates, sources=src).select("run_id").unique()
    runs = (
        scan(lake, "schedule_rev", dates=dates, sources=src)
        .select("run_id", "seq", "train_no", "sched_arr")
    )
    act = (
        scan(lake, "actual", dates=dates, sources=src)
        .filter(pl.col("label_eligible"))
        .select("run_id", "seq", "station", "act_arr", "arr_delay_min", "dep_delay_min")
        .join(bad, on="run_id", how="anti")
        .join(runs, on=["run_id", "seq"], how="inner")
        .with_columns(
            pl.coalesce(
                pl.col("arr_delay_min").cast(pl.Float64),
                (pl.col("act_arr") - pl.col("sched_arr")).dt.total_seconds() / 60.0,
            ).alias("arr_d"),
        )
        .with_columns(pl.coalesce("arr_d", pl.col("dep_delay_min").cast(pl.Float64)).alias("any_d"))
        .select("train_no", "station", "arr_d", "any_d")
        .collect()
    )
    arr = act.filter(pl.col("arr_d").is_not_null())
    ts_arr = arr.group_by("train_no", "station").agg(
        pl.col("arr_d").median().cast(pl.Float32).alias("hist_target_delay_med"),
        pl.len().cast(pl.Int32).alias("hist_n"),
    )
    ts_any = (
        act.filter(pl.col("any_d").is_not_null())
        .group_by("train_no", "station")
        .agg(pl.col("any_d").median().cast(pl.Float32).alias("hist_issue_delay_med"))
    )
    st_arr = arr.group_by("station").agg(
        pl.col("arr_d").median().cast(pl.Float32).alias("hist_station_delay_med")
    )
    td = dates if isinstance(dates, tuple) else ((min(dates), max(dates)) if dates else None)
    return Hist(ts_arr=ts_arr, ts_any=ts_any, st_arr=st_arr, train_dates=td)
