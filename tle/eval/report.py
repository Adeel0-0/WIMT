"""Markdown / JSON rendering of evaluation tables."""
from __future__ import annotations

import json
import math
from datetime import date, datetime
from pathlib import Path

import polars as pl

# Columns rendered as percentages (values are shares in [0, 1]).
SHARE_COLS = {"within5", "coverage", "nominal", "empirical", "share_large"}
# Columns already expressed in percent.
PCT_COLS = {"pct"}

HOW_TO_READ = (
    "**How to read this.** Every forecast predicts the *residual* "
    "r = (actual arrival delay at the target) - (delay at the last reported event, d_last); "
    "the ETA is scheduled arrival + d_last + predicted r. *Carry-forward* is the baseline "
    "that predicts r = 0 (the train keeps its current delay). Errors are in minutes, "
    "error = q50 - r, positive = predicted too late. MAE / median / p90 are of |error|; "
    "bias is mean error; within5 is the share of forecasts within 5 minutes. *Coverage* is "
    "the share of actual residuals inside the [q10, q90] interval (nominal 80%); width is "
    "q90 - q10. Pinball is the mean quantile loss over q10/q50/q90 and the interval score is "
    "the Gneiting-Raftery score of the 80% interval (lower is better for both). In paired "
    "comparisons delta = MAE(model) - MAE(base): negative means the model is better; the 95% "
    "CI comes from resampling whole service days. All models are scored on the same rows "
    "(common support)."
)


def _fmt(col: str, v) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        if math.isnan(v):
            return "n/a"
        if col in SHARE_COLS:
            return f"{100 * v:.1f}%"
        if col in PCT_COLS:
            return f"{v:+.1f}%"
        return f"{v:.1f}"
    if isinstance(v, bool):
        return "yes" if v else "no"
    return str(v).replace("|", "\\|")


def table_to_markdown(df: pl.DataFrame) -> str:
    cols = df.columns
    lines = ["| " + " | ".join(cols) + " |",
             "|" + "|".join("---" if df.schema[c] in (pl.Utf8, pl.Categorical, pl.Date)
                            else "---:" for c in cols) + "|"]
    for row in df.iter_rows():
        lines.append("| " + " | ".join(_fmt(c, v) for c, v in zip(cols, row)) + " |")
    if df.height == 0:
        lines.append("| " + " | ".join("" for _ in cols) + " |")
    return "\n".join(lines)


def _meta_value(v) -> str:
    if isinstance(v, dict):
        return "; ".join(f"{k}: {_meta_value(x)}" for k, x in v.items())
    if isinstance(v, (list, tuple)):
        return " to ".join(_meta_value(x) for x in v) if len(v) == 2 and all(
            isinstance(x, (date, datetime)) for x in v) else ", ".join(_meta_value(x) for x in v)
    return str(v)


def render_report(meta: dict, tables: dict[str, pl.DataFrame]) -> str:
    """Markdown report: title, meta bullet list, how-to-read paragraph, one section per table.

    Recognised meta keys (any others are listed too): title, data_source, splits
    (name -> (start, end)), rows_per_split (name -> int), lag, model_versions (name -> str).
    """
    meta = dict(meta)
    title = meta.pop("title", "Rail ETA evaluation")
    labels = {"data_source": "Data source", "splits": "Split dates",
              "rows_per_split": "Rows per split", "lag": "Reporting lag assumption",
              "model_versions": "Model versions"}
    out = [f"# {title}", ""]
    for k in [*[k for k in labels if k in meta], *[k for k in meta if k not in labels]]:
        out.append(f"- **{labels.get(k, k)}**: {_meta_value(meta[k])}")
    out += ["", HOW_TO_READ, ""]
    for name, df in tables.items():
        out += [f"## {name}", "", table_to_markdown(df), ""]
    return "\n".join(out)


def write_report(text: str, path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _json_default(o):
    if isinstance(o, (date, datetime)):
        return o.isoformat()
    return str(o)


def _clean(v):
    return None if isinstance(v, float) and (math.isnan(v) or math.isinf(v)) else v


def to_json(tables: dict[str, pl.DataFrame], path, meta: dict | None = None) -> Path:
    """{"meta": ..., "tables": {name: {"columns": [...], "rows": [{...}, ...]}}} (NaN -> null)."""
    payload = {"meta": meta or {}, "tables": {
        name: {"columns": df.columns,
               "rows": [{k: _clean(v) for k, v in r.items()} for r in df.to_dicts()]}
        for name, df in tables.items()}}
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, default=_json_default, indent=1), encoding="utf-8")
    return path
