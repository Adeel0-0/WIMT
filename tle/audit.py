"""Data-quality audit over a `ValidationResult`, rendered as a markdown report."""
from __future__ import annotations

from pathlib import Path

import polars as pl

from tle.ingest.validate import ValidationResult, delay_mismatch_rows

PERCENTILES = (0.10, 0.50, 0.90, 0.99)


def _share(n: int, d: int) -> float | None:
    return None if d == 0 else n / d


def _counts(df: pl.DataFrame, col: str) -> dict[str, int]:
    if df.height == 0:
        return {}
    g = df.group_by(col).agg(pl.len().alias("n")).sort(["n", col], descending=[True, False])
    return {str(k): int(v) for k, v in zip(g[col].to_list(), g["n"].to_list())}


def build_audit(result: ValidationResult, *, min_station_stops: int = 20, top_n: int = 10) -> dict:
    clean = result.clean
    sched, obs = clean.get("schedule_rev"), clean.get("observation")
    act, exc = clean.get("actual"), clean.get("exception")

    tables = sorted(set(clean.frames) | set(result.quarantine))
    rows = {
        t: {
            "clean": clean.get(t).height if t in clean.frames else 0,
            "quarantined": result.quarantine[t].height if t in result.quarantine else 0,
        }
        for t in tables
    }

    run_ids = pl.concat([f.select("run_id") for f in (sched, obs, act, exc)]).drop_nulls().unique()
    n_runs = run_ids.height
    n_trains = run_ids.select(pl.col("run_id").str.split(":").list.first()).n_unique() if n_runs else 0

    dates = pl.concat([f.select("service_date") for f in (sched, obs, act, exc)]).drop_nulls()
    dmin = dates["service_date"].min() if dates.height else None
    dmax = dates["service_date"].max() if dates.height else None

    quarantine_reasons = {}
    for t, q in result.quarantine.items():
        if q.height:
            exploded = q.select(pl.col("_reason").str.split(";")).explode("_reason")
            quarantine_reasons[t] = _counts(exploded, "_reason")

    # label quality over clean actual rows
    n_act = act.height
    rep = act["arr_reported"]
    n_true = int((rep == True).sum())  # noqa: E712
    n_false = int((rep == False).sum())  # noqa: E712
    n_null = int(rep.is_null().sum())
    eligible = act.filter(pl.col("label_eligible").fill_null(False))
    delays = eligible["arr_delay_min"].drop_nulls().cast(pl.Float64)
    pct = {
        f"p{round(p * 100)}": (None if delays.len() == 0 else float(delays.quantile(p, interpolation="linear")))
        for p in PERCENTILES
    }

    # observations per run, over all runs known to the batch (zero for runs without any)
    per_run = run_ids.join(obs.group_by("run_id").agg(pl.len().alias("n")), on="run_id", how="left")
    obs_median = float(per_run["n"].fill_null(0).median()) if n_runs else None

    # stations by missing-actual rate
    have = act.filter(pl.col("act_arr").is_not_null() | pl.col("act_dep").is_not_null()) \
        .select("run_id", "seq").unique().with_columns(has=pl.lit(True))
    stops = (
        sched.select("run_id", "seq", "station")
        .join(have, on=["run_id", "seq"], how="left")
        .group_by("station")
        .agg(pl.len().alias("scheduled"), pl.col("has").is_null().sum().alias("missing"))
        .filter(pl.col("scheduled") >= min_station_stops)
        .with_columns(rate=pl.col("missing") / pl.col("scheduled"))
        .sort(["rate", "scheduled", "station"], descending=[True, True, False])
        .head(top_n)
    )
    top_missing = [
        {"station": s, "scheduled": int(n), "missing": int(m), "rate": float(r)}
        for s, n, m, r in stops.select("station", "scheduled", "missing", "rate").iter_rows()
    ]

    tol = result.params.get("mismatch_tol_min", 1)
    mm = delay_mismatch_rows(obs, sched, tol)
    n_comp = int(mm["comparable"].sum()) if mm.height else 0
    n_mm = int(mm["mismatch"].sum()) if mm.height else 0
    flags = _counts(result.run_flags, "flag")

    return {
        "rows": rows,
        "n_runs": n_runs,
        "n_trains": n_trains,
        "service_date_min": dmin.isoformat() if dmin else None,
        "service_date_max": dmax.isoformat() if dmax else None,
        "exceptions_by_kind": _counts(exc, "kind"),
        "quarantine_reasons": quarantine_reasons,
        "run_flags": flags,
        "label_quality": {
            "n_actual": n_act,
            "arr_reported_true": _share(n_true, n_act),
            "arr_reported_false": _share(n_false, n_act),
            "arr_reported_null": _share(n_null, n_act),
            "label_eligible": _share(eligible.height, n_act),
            "arr_delay_percentiles": pct,
            "n_eligible_delays": delays.len(),
        },
        "obs_per_run_median": obs_median,
        "top_missing_stations": top_missing,
        "min_station_stops": min_station_stops,
        "mismatch": {
            "tol_min": tol,
            "comparable_obs": n_comp,
            "mismatched_obs": n_mm,
            "obs_rate": _share(n_mm, n_comp),
            "runs_flagged": flags.get("delay_mismatch", 0),
            "run_rate": _share(flags.get("delay_mismatch", 0), n_runs),
        },
    }


# --------------------------------------------------------------------------- markdown

def _fmt(v) -> str:
    if v is None:
        return "–"
    if isinstance(v, float):
        return f"{v:.3f}" if abs(v) < 10 else f"{v:.1f}"
    return str(v)


def _pct(v) -> str:
    return "–" if v is None else f"{v * 100:.1f}%"


def _table(header: list[str], body: list[list]) -> list[str]:
    out = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    if not body:
        out.append("| " + " | ".join(["(none)"] + [""] * (len(header) - 1)) + " |")
    out += ["| " + " | ".join(_fmt(c) for c in r) + " |" for r in body]
    return out


def render_markdown(audit: dict, title: str) -> str:
    a = audit
    lq, mm = a["label_quality"], a["mismatch"]
    L = [f"# {title}", ""]

    L += ["## Overview", ""]
    L += _table(["metric", "value"], [
        ["runs", a["n_runs"]], ["trains", a["n_trains"]],
        ["service_date min", a["service_date_min"]], ["service_date max", a["service_date_max"]],
        ["observations per run (median)", a["obs_per_run_median"]],
    ]) + [""]

    L += ["## Rows per table", ""]
    L += _table(["table", "clean", "quarantined"],
                [[t, r["clean"], r["quarantined"]] for t, r in a["rows"].items()]) + [""]

    L += ["## Quarantine reasons", ""]
    L += _table(["table", "reason", "rows"],
                [[t, k, v] for t, d in a["quarantine_reasons"].items() for k, v in d.items()]) + [""]

    L += ["## Run flags", ""]
    L += _table(["flag", "runs"], [[k, v] for k, v in a["run_flags"].items()]) + [""]

    L += ["## Exceptions", ""]
    L += _table(["kind", "rows"], [[k, v] for k, v in a["exceptions_by_kind"].items()]) + [""]

    L += ["## Label quality", "", f"Actual rows: {lq['n_actual']}", ""]
    L += _table(["measure", "share"], [
        ["arr_reported = True", _pct(lq["arr_reported_true"])],
        ["arr_reported = False", _pct(lq["arr_reported_false"])],
        ["arr_reported = null", _pct(lq["arr_reported_null"])],
        ["label_eligible", _pct(lq["label_eligible"])],
    ]) + [""]
    L += [f"Arrival delay over eligible labels (min, n={lq['n_eligible_delays']}):", ""]
    L += _table(list(lq["arr_delay_percentiles"]), [list(lq["arr_delay_percentiles"].values())]) + [""]

    L += ["## Delay mismatch", ""]
    L += _table(["measure", "value"], [
        ["tolerance (min)", mm["tol_min"]],
        ["comparable observations", mm["comparable_obs"]],
        ["mismatched observations", mm["mismatched_obs"]],
        ["observation mismatch rate", _pct(mm["obs_rate"])],
        ["runs flagged", mm["runs_flagged"]],
        ["run mismatch rate", _pct(mm["run_rate"])],
    ]) + [""]

    L += [f"## Stations by missing-actual rate (≥ {a['min_station_stops']} scheduled stops)", ""]
    L += _table(["station", "scheduled", "missing", "rate"],
                [[s["station"], s["scheduled"], s["missing"], _pct(s["rate"])]
                 for s in a["top_missing_stations"]]) + [""]
    return "\n".join(L)


def write_report(audit: dict, path: Path, title: str = "Data audit") -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_markdown(audit, title), encoding="utf-8")
    return path


__all__ = ["build_audit", "render_markdown", "write_report"]
