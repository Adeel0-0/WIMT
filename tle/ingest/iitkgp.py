"""IIT Kharagpur RSTGCN archive adapter (Indian-Railway-Network-and-Delays.zip, Sep 2024).

Licence per catalogue: CC BY-SA 4.0. Files used (located by basename anywhere in the zip
or directory):
  train_routes_delays_Sep2024.csv  train, date, station, sch_arr, act_arr, arr_delay,
                                   sch_dep, act_dep, dep_delay
  train_routes_Sep2024.csv         stnSerialNumber, trainNumber, trainName, station_code,
                                   station_name, distance, arrivalTime, departureTime
  IRN_edges.csv                    from, to, distance, ntrains
  stations_zones_mapping.json      {station_code: zone}

Value formats have NOT been checked against the real archive yet, so parsing is tolerant
and every failure is counted in `self.stats` (see docs/handoffs/C3.md).

Time rules
  * Clock-only times ("HH:MM[:SS]") are IST. Scheduled times of a run are laid out in stop
    order (arr then dep of each stop) and resolved with the same rule as
    `timeutil.resolve_rollover`: a step backwards of more than 6 h means midnight passed.
  * Actual clock times are placed on the calendar day that puts them nearest to
    `sched + raw delay` (within +-12 h). Where the scheduled time is missing they fall
    back to the same rollover rule over the run's actual times.
  * A field that already carries a date ("01-09-2024 23:10", ISO, ...) is used as-is (IST).
  * Raw delays are kept exactly as given; consistency with the times is validation's job.
"""
from __future__ import annotations

import io
import json
import zipfile
from datetime import datetime
from pathlib import Path

import polars as pl

from tle.core.ids import event_id_expr, run_id_expr
from tle.core.timeutil import IST_NAME
from tle.ingest.base import EventBatch
from tle.ingest.labels import label_eligible_expr

SOURCE = "iitkgp"

FILES = {
    "delays": "train_routes_delays_Sep2024.csv",
    "routes": "train_routes_Sep2024.csv",
    "edges": "IRN_edges.csv",
    "zones": "stations_zones_mapping.json",
}

PLACEHOLDERS = {
    "", "-", "--", "---", "na", "n/a", "nan", "none", "null", "nil",
    "source", "destination", "src", "dstn", "dest",
}
DATE_FORMATS = ("%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%y", "%d.%m.%Y", "%Y/%m/%d", "%d-%b-%Y", "%d %b %Y")
DATETIME_FORMATS = (
    "%d-%m-%Y %H:%M", "%d-%m-%Y %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y %H:%M:%S",
)
CLOCK_RE = r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$"
ROLLOVER_MIN = 6 * 60
DAY_MS = 86_400_000

TIME_COLS = ("sch_arr", "act_arr", "sch_dep", "act_dep")
DELAY_COLS = ("arr_delay", "dep_delay")


# ----------------------------------------------------------------------------- helpers

def _norm_cols(df: pl.DataFrame) -> pl.DataFrame:
    df = df.rename({c: c.strip().lower() for c in df.columns})
    return df.with_columns(pl.all().cast(pl.Utf8))


def _clean(col: str) -> pl.Expr:
    """Strip; placeholders (case-insensitive) -> null."""
    s = pl.col(col).cast(pl.Utf8).str.strip_chars()
    return pl.when(s.str.to_lowercase().is_in(list(PLACEHOLDERS))).then(None).otherwise(s).alias(col)


def _train_expr(col: str) -> pl.Expr:
    s = pl.col(col).str.strip_chars().str.replace(r"\.0+$", "")
    return pl.when(s.str.contains(r"^\d+$")).then(s.str.zfill(5)).otherwise(s)


def _code_expr(col: str) -> pl.Expr:
    return pl.col(col).str.strip_chars().str.to_uppercase()


def _date_expr(col: str) -> pl.Expr:
    s = pl.col(col).str.strip_chars().str.replace(r"[ T]\d{1,2}:\d{2}(:\d{2})?$", "")
    return pl.coalesce([s.str.to_date(f, strict=False) for f in DATE_FORMATS])


def _clock_min_expr(col: str) -> pl.Expr:
    s = pl.col(col)
    h = s.str.extract(CLOCK_RE, 1).cast(pl.Int32)
    m = s.str.extract(CLOCK_RE, 2).cast(pl.Int32)
    ok = h.is_not_null() & (h < 48) & (m < 60)  # tolerate "24:10"-style overflow
    return pl.when(ok).then(h * 60 + m).otherwise(None)


def _full_dt_expr(col: str) -> pl.Expr:
    s = pl.col(col)
    naive = pl.coalesce([s.str.to_datetime(f, strict=False, time_unit="ms") for f in DATETIME_FORMATS])
    return naive.dt.replace_time_zone(IST_NAME).dt.convert_time_zone("UTC")


def _delay_expr(col: str) -> pl.Expr:
    s = pl.col(col).str.strip_chars().str.replace_all(r"(?i)\s*(min|mins|minutes|m)\.?$", "")
    num = s.str.extract(r"^([+-]?\d+(?:\.\d+)?)$", 1).cast(pl.Float64).round(0).cast(pl.Int32)
    hm = s.str.extract_groups(r"^([+-]?)(\d+):(\d{2})$")
    hm_val = hm.struct.field("2").cast(pl.Int32) * 60 + hm.struct.field("3").cast(pl.Int32)
    hm_val = pl.when(hm.struct.field("1") == "-").then(-hm_val).otherwise(hm_val)
    ontime = s.str.to_lowercase().is_in(["right time", "on time", "ontime", "rt"])
    return pl.coalesce([num, hm_val, pl.when(ontime).then(pl.lit(0, pl.Int32))])


def _ist_midnight_utc(date_col: str) -> pl.Expr:
    return (
        pl.col(date_col).cast(pl.Datetime("ms"))
        .dt.replace_time_zone(IST_NAME).dt.convert_time_zone("UTC")
    )


def _rollover_day(min_col: str, part: str) -> pl.Expr:
    """Day offset per event, frame already sorted in run stop order (resolve_rollover rule)."""
    m = pl.col(min_col)
    prev = m.shift(1).forward_fill().over(part)
    flag = (m < prev - ROLLOVER_MIN).fill_null(False)
    return flag.cast(pl.Int32).cum_sum().over(part)


def _count_fail(df: pl.DataFrame, raw: str, parsed: pl.Expr) -> int:
    return int(df.select((pl.col(raw).is_not_null() & parsed.is_null()).sum()).item())


# ----------------------------------------------------------------------------- reading

def _read_members(path: str) -> dict[str, bytes]:
    """Return {logical_name: bytes} for the files we know, from a zip or a directory."""
    want = {v.lower(): k for k, v in FILES.items()}
    out: dict[str, bytes] = {}
    p = Path(path)
    if p.is_file() and zipfile.is_zipfile(p):
        with zipfile.ZipFile(p) as zf:
            for info in zf.infolist():
                if info.is_dir() or "__macosx" in info.filename.lower():
                    continue
                base = info.filename.replace("\\", "/").rsplit("/", 1)[-1].lower()
                if base in want and want[base] not in out:
                    out[want[base]] = zf.read(info)
    elif p.is_dir():
        for f in sorted(p.rglob("*")):
            if f.is_file() and f.name.lower() in want and want[f.name.lower()] not in out:
                out[want[f.name.lower()]] = f.read_bytes()
    else:
        raise FileNotFoundError(f"iitkgp: {path} is neither a zip file nor a directory")
    return out


def _csv(data: bytes | None) -> pl.DataFrame | None:
    if data is None:
        return None
    return pl.read_csv(io.BytesIO(data), infer_schema=False, encoding="utf8-lossy", truncate_ragged_lines=True)


# ----------------------------------------------------------------------------- adapter

class IitkgpAdapter:
    name = SOURCE

    def __init__(self) -> None:
        self.stats: dict[str, int] = {}

    def load(self, path: str, *, ingested_at: datetime) -> EventBatch:
        members = _read_members(path)
        if "delays" not in members:
            raise FileNotFoundError(f"iitkgp: {FILES['delays']} not found in {path}")
        zones = None
        if "zones" in members:
            zones = json.loads(members["zones"].decode("utf-8", errors="replace"))
        return self.from_frames(
            _csv(members["delays"]), _csv(members.get("routes")), _csv(members.get("edges")), zones,
            ingested_at=ingested_at,
        )

    def from_frames(
        self,
        delays_df: pl.DataFrame,
        routes_df: pl.DataFrame | None = None,
        edges_df: pl.DataFrame | None = None,
        zones: dict | None = None,
        *,
        ingested_at: datetime,
    ) -> EventBatch:
        st: dict[str, int] = {}
        self.stats = st
        batch = EventBatch(SOURCE)
        ing = pl.lit(ingested_at).cast(pl.Datetime("ms", "UTC"))

        routes = self._routes(routes_df, st)
        d = self._delays(delays_df, routes, st)

        # ---- long format: one row per (run, stop, k) with k=0 arr, k=1 dep
        parts = []
        for k, ev in ((0, "arr"), (1, "dep")):
            parts.append(d.select(
                "run_id", "service_date", "seq",
                pl.lit(k, pl.Int8).alias("k"),
                pl.col(f"sch_{ev}").alias("sch_raw"), pl.col(f"act_{ev}").alias("act_raw"),
                pl.col(f"{ev}_delay_min").alias("delay"),
            ))
        lg = pl.concat(parts).sort("run_id", "seq", "k").with_columns(
            _clock_min_expr("sch_raw").alias("sch_m"), _full_dt_expr("sch_raw").alias("sch_full"),
            _clock_min_expr("act_raw").alias("act_m"), _full_dt_expr("act_raw").alias("act_full"),
            _ist_midnight_utc("service_date").alias("base"),
        )
        for side in ("sch", "act"):
            st[f"{side}_time_parse_fail"] = _count_fail(
                lg, f"{side}_raw", pl.coalesce([pl.col(f"{side}_m").cast(pl.Float64), pl.col(f"{side}_full").dt.epoch("ms").cast(pl.Float64)])
            )
        lg = lg.with_columns(
            _rollover_day("sch_m", "run_id").alias("sch_day"),
            _rollover_day("act_m", "run_id").alias("act_day_seq"),
        ).with_columns(
            pl.coalesce([
                pl.col("sch_full"),
                pl.col("base") + pl.duration(days=pl.col("sch_day"), minutes=pl.col("sch_m")),
            ]).alias("sched_at"),
        )
        cand = pl.col("base") + pl.duration(minutes=pl.col("act_m"))
        ref = pl.col("sched_at") + pl.duration(minutes=pl.col("delay").fill_null(0))
        k_days = ((ref - cand).dt.total_milliseconds() / DAY_MS).round(0).cast(pl.Int32)
        lg = lg.with_columns(
            pl.coalesce([
                pl.col("act_full"),
                pl.when(pl.col("sched_at").is_not_null()).then(cand + pl.duration(days=k_days)),
                pl.col("base") + pl.duration(days=pl.col("act_day_seq"), minutes=pl.col("act_m")),
            ]).alias("actual_at"),
        )
        st["sched_events_rolled_over"] = int(lg.select((pl.col("sch_day") > 0).sum()).item())
        st["act_events_next_day_or_later"] = int(lg.select(
            ((pl.col("actual_at") - pl.col("base")).dt.total_milliseconds() >= DAY_MS).sum()).item())

        arr = lg.filter(pl.col("k") == 0).select("run_id", "seq", pl.col("sched_at").alias("sched_arr"), pl.col("actual_at").alias("act_arr"))
        dep = lg.filter(pl.col("k") == 1).select("run_id", "seq", pl.col("sched_at").alias("sched_dep"), pl.col("actual_at").alias("act_dep"))
        w = d.drop(*TIME_COLS).join(arr, on=["run_id", "seq"], how="left").join(dep, on=["run_id", "seq"], how="left")

        # ---- schedule_rev
        batch.put("schedule_rev", w.select(
            "run_id", "train_no", "service_date", "seq", "station", "sched_arr", "sched_dep",
            "stop_kind", "train_name", pl.lit(None, pl.Utf8).alias("category"), pl.lit(SOURCE).alias("source"),
        ))

        # ---- observation
        obs = []
        for ev, col, dcol in (("ARR", "act_arr", "arr_delay_min"), ("DEP", "act_dep", "dep_delay_min")):
            obs.append(w.filter(pl.col(col).is_not_null()).select(
                "run_id", "service_date", "seq", "station",
                pl.lit(ev).alias("event"), pl.col(col).alias("occurred_at"), pl.col(dcol).alias("delay_min"),
            ))
        o = pl.concat(obs).with_columns(pl.lit(SOURCE).alias("source")).with_columns(
            event_id_expr("source", "run_id", "seq", "station", "event"),
            pl.lit(None, pl.Datetime("ms", "UTC")).alias("available_at"),
            pl.lit("unknown").alias("availability"),
            ing.alias("ingested_at"),
            pl.lit(None, pl.Boolean).alias("reported"),
        )
        batch.put("observation", o)

        # ---- actual
        a = w.select(
            "run_id", "service_date", "seq", "station", "act_arr", "act_dep",
            pl.lit(None, pl.Boolean).alias("arr_reported"), pl.lit(None, pl.Boolean).alias("dep_reported"),
            "arr_delay_min", "dep_delay_min",
            pl.lit(None, pl.Float32).alias("run_quality"),
            pl.lit(SOURCE).alias("source"),
            pl.lit(None, pl.Datetime("ms", "UTC")).alias("known_at"),
        ).with_columns(label_eligible_expr().alias("label_eligible"))
        batch.put("actual", a)

        batch.put("station", self._stations(routes_df, d, zones))
        if edges_df is not None:
            batch.put("edge", self._edges(edges_df, st))
        return batch

    # ------------------------------------------------------------------ pieces

    def _routes(self, routes_df: pl.DataFrame | None, st: dict) -> pl.DataFrame | None:
        if routes_df is None:
            st["route_rows"] = 0
            return None
        r = _norm_cols(routes_df)
        r = r.with_columns([_clean(c) for c in r.columns])
        need = {"stnserialnumber", "trainnumber", "station_code"}
        if not need <= set(r.columns):
            st["route_rows"] = 0
            st["routes_missing_columns"] = 1
            return None
        r = r.select(
            _train_expr("trainnumber").alias("train_no"),
            _code_expr("station_code").alias("station"),
            pl.col("stnserialnumber").cast(pl.Float64, strict=False).cast(pl.Int32, strict=False).alias("route_seq"),
            (pl.col("trainname").str.strip_chars() if "trainname" in r.columns else pl.lit(None, pl.Utf8)).alias("train_name"),
        )
        st["route_rows"] = r.height
        st["route_seq_parse_fail"] = int(r["route_seq"].is_null().sum())
        return r.filter(pl.col("train_no").is_not_null() & pl.col("station").is_not_null())

    def _delays(self, delays_df: pl.DataFrame, routes: pl.DataFrame | None, st: dict) -> pl.DataFrame:
        d = _norm_cols(delays_df)
        for c in ("train", "date", "station", *TIME_COLS, *DELAY_COLS):
            if c not in d.columns:
                d = d.with_columns(pl.lit(None, pl.Utf8).alias(c))
        d = d.with_row_index("_row").with_columns([_clean(c) for c in ("train", "date", "station", *TIME_COLS, *DELAY_COLS)])
        st["delay_rows_in"] = d.height
        d = d.with_columns(
            _train_expr("train").alias("train_no"),
            _code_expr("station").alias("station"),
            _date_expr("date").alias("service_date"),
            *[_delay_expr(c).alias(f"{c[:3]}_delay_min") for c in DELAY_COLS],
        )
        st["date_parse_fail"] = _count_fail(d, "date", pl.col("service_date"))
        for c in DELAY_COLS:
            st[f"{c}_parse_fail"] = _count_fail(d, c, pl.col(f"{c[:3]}_delay_min"))
        keep = pl.col("train_no").is_not_null() & pl.col("station").is_not_null() & pl.col("service_date").is_not_null()
        st["delay_rows_dropped_missing_key"] = int(d.select((~keep).sum()).item())
        d = d.filter(keep).with_columns(run_id_expr("train_no", "service_date"))

        # ---- seq: route stnSerialNumber where the whole run joins uniquely, else row order
        if routes is not None:
            rk = routes.unique(["train_no", "station"], keep="first", maintain_order=True)
            d = d.join(rk.select("train_no", "station", "route_seq"), on=["train_no", "station"], how="left")
            names = routes.filter(pl.col("train_name").is_not_null()).group_by("train_no").agg(pl.col("train_name").first())
            d = d.join(names, on="train_no", how="left")
            bounds = routes.group_by("train_no").agg(
                pl.col("route_seq").min().alias("r_min"), pl.col("route_seq").max().alias("r_max"))
            d = d.join(bounds, on="train_no", how="left")
        else:
            d = d.with_columns(
                pl.lit(None, pl.Int32).alias("route_seq"), pl.lit(None, pl.Utf8).alias("train_name"),
                pl.lit(None, pl.Int32).alias("r_min"), pl.lit(None, pl.Int32).alias("r_max"))
        use_route = (
            pl.col("route_seq").is_not_null().all() & (pl.col("route_seq").n_unique() == pl.len())
        ).over("run_id")
        d = d.with_columns(use_route.alias("_use_route"),
                           pl.col("_row").rank("ordinal").over("run_id").cast(pl.Int32).alias("_row_seq"))
        d = d.with_columns(
            pl.when(pl.col("_use_route")).then(pl.col("route_seq")).otherwise(pl.col("_row_seq")).cast(pl.Int16).alias("seq")
        )
        runs = d.group_by("run_id").agg(pl.col("_use_route").first())
        st["runs"] = runs.height
        st["runs_seq_fallback_row_order"] = int((~runs["_use_route"]).sum())
        lo = pl.when(pl.col("_use_route")).then(pl.col("r_min")).otherwise(pl.col("seq").min().over("run_id"))
        hi = pl.when(pl.col("_use_route")).then(pl.col("r_max")).otherwise(pl.col("seq").max().over("run_id"))
        d = d.with_columns(
            pl.when(pl.col("seq") == lo).then(pl.lit("origin"))
            .when(pl.col("seq") == hi).then(pl.lit("terminus"))
            .otherwise(pl.lit("passenger")).alias("stop_kind")
        )
        return d.sort("run_id", "seq")

    def _stations(self, routes_df: pl.DataFrame | None, d: pl.DataFrame, zones: dict | None) -> pl.DataFrame:
        frames = [d.select(pl.col("station").alias("code"), pl.lit(None, pl.Utf8).alias("name"))]
        if routes_df is not None:
            r = _norm_cols(routes_df)
            if "station_code" in r.columns:
                r = r.with_columns([_clean(c) for c in r.columns])
                frames.insert(0, r.select(
                    _code_expr("station_code").alias("code"),
                    (pl.col("station_name").str.strip_chars() if "station_name" in r.columns else pl.lit(None, pl.Utf8)).alias("name"),
                ))
        if zones:
            frames.append(pl.DataFrame({"code": [str(k).strip().upper() for k in zones]},
                                       schema={"code": pl.Utf8}).with_columns(pl.lit(None, pl.Utf8).alias("name")))
        s = pl.concat(frames).filter(pl.col("code").is_not_null())
        s = s.group_by("code", maintain_order=True).agg(pl.col("name").drop_nulls().first())
        zmap = pl.DataFrame(
            {"code": [str(k).strip().upper() for k in (zones or {})],
             "zone": [None if v is None else str(v).strip() or None for v in (zones or {}).values()]},
            schema={"code": pl.Utf8, "zone": pl.Utf8},
        ).unique("code", keep="first")
        return s.join(zmap, on="code", how="left").with_columns(pl.lit(SOURCE).alias("source"))

    def _edges(self, edges_df: pl.DataFrame, st: dict) -> pl.DataFrame:
        e = _norm_cols(edges_df)
        e = e.with_columns([_clean(c) for c in e.columns])
        for c in ("from", "to", "distance", "ntrains"):
            if c not in e.columns:
                e = e.with_columns(pl.lit(None, pl.Utf8).alias(c))
        out = e.select(
            _code_expr("from").alias("from_code"), _code_expr("to").alias("to_code"),
            pl.col("distance").cast(pl.Float64, strict=False).alias("km"),
            pl.col("ntrains").cast(pl.Float64, strict=False).round(0).cast(pl.Int32).alias("n_trains"),
            pl.lit(SOURCE).alias("source"),
        )
        st["edge_rows_in"] = out.height
        out = out.filter(pl.col("from_code").is_not_null() & pl.col("to_code").is_not_null())
        st["edge_rows_dropped"] = st["edge_rows_in"] - out.height
        return out
