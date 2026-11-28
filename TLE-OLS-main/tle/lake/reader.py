"""Lake reader: canonical LazyFrames (polars) and DuckDB views over the parquet lake."""
from __future__ import annotations

from datetime import date
from pathlib import Path

import polars as pl

from tle.core.schema import PARTITIONED, TABLES
from tle.lake.writer import PART_FILE, table_dir

_HIVE_EVENTS = {"service_date": pl.Date, "source": pl.Utf8}
_HIVE_REF = {"source": pl.Utf8}


def _canonical(lf: pl.LazyFrame, table: str) -> pl.LazyFrame:
    schema = TABLES[table]
    have = lf.collect_schema().names()
    return lf.select([
        (pl.col(c).cast(t) if c in have else pl.lit(None, dtype=t)).alias(c)
        for c, t in schema.items()
    ])


def _date_ok(d: date, dates) -> bool:
    if dates is None:
        return True
    if isinstance(dates, tuple):
        lo, hi = dates
        return lo <= d <= hi
    return d in set(dates)


def _src_dirs(parent: Path, sources: list[str] | None) -> list[Path]:
    want = set(sources) if sources is not None else None
    return [
        s for s in sorted(parent.glob("source=*"))
        if want is None or s.name.split("=", 1)[1] in want
    ]


def list_files(root: Path, table: str, *, dates=None, sources: list[str] | None = None) -> list[Path]:
    """Partition files for `table`, pruned by service_date / source using the path only."""
    base = table_dir(root, table)
    if not base.exists():
        return []
    out: list[Path] = []
    if table in PARTITIONED:
        for ddir in sorted(base.glob("service_date=*")):
            try:
                d = date.fromisoformat(ddir.name.split("=", 1)[1])
            except ValueError:
                continue
            if _date_ok(d, dates):
                out += [s / PART_FILE for s in _src_dirs(ddir, sources) if (s / PART_FILE).exists()]
    else:
        out += [s / PART_FILE for s in _src_dirs(base, sources) if (s / PART_FILE).exists()]
    return out


def scan(
    root: Path,
    table: str,
    *,
    dates: list[date] | tuple[date, date] | None = None,
    sources: list[str] | None = None,
) -> pl.LazyFrame:
    """LazyFrame with exactly the canonical columns/dtypes of TABLES[table].

    `dates` is a list of service_dates or an inclusive (lo, hi) tuple; it is ignored for
    reference tables. A missing table (or no matching partitions) gives an empty frame.
    """
    if table not in TABLES:
        raise KeyError(f"unknown table {table!r}")
    files = list_files(root, table, dates=dates if table in PARTITIONED else None, sources=sources)
    if not files:
        return pl.LazyFrame(schema=TABLES[table])
    hive = _HIVE_EVENTS if table in PARTITIONED else _HIVE_REF
    lf = pl.scan_parquet([str(f) for f in files], hive_partitioning=True, hive_schema=hive)
    return _canonical(lf, table)


def _sql_type(dtype: pl.DataType) -> str:
    if isinstance(dtype, pl.Datetime):
        return "TIMESTAMPTZ" if dtype.time_zone else "TIMESTAMP"
    mapping = {
        pl.Utf8: "VARCHAR", pl.Date: "DATE", pl.Boolean: "BOOLEAN", pl.Int16: "SMALLINT",
        pl.Int32: "INTEGER", pl.Int64: "BIGINT", pl.Float32: "FLOAT", pl.Float64: "DOUBLE",
    }
    for k, v in mapping.items():
        if dtype == k:
            return v
    raise TypeError(f"no SQL type for {dtype}")


def duckdb_view(con, root: Path, table: str, name: str | None = None) -> str:
    """Create (or replace) a DuckDB view over the table's parquet files. Returns the view name.

    Columns follow the canonical schema order; partition columns come from the hive path.
    If the table has no files yet the view is an empty, correctly typed relation.
    The glob is evaluated when the view is queried, so later writes are visible.
    """
    if table not in TABLES:
        raise KeyError(f"unknown table {table!r}")
    name = name or table
    schema = TABLES[table]
    qname = '"' + name.replace('"', '""') + '"'
    if not list_files(root, table):
        cols = ", ".join(f'CAST(NULL AS {_sql_type(t)}) AS "{c}"' for c, t in schema.items())
        con.execute(f"CREATE OR REPLACE VIEW {qname} AS SELECT {cols} WHERE false")
        return name
    base = table_dir(root, table).resolve().as_posix().replace("'", "''")
    if table in PARTITIONED:
        glob = f"{base}/*/*/{PART_FILE}"
        hive_types = "{'service_date': 'DATE', 'source': 'VARCHAR'}"
    else:
        glob = f"{base}/*/{PART_FILE}"
        hive_types = "{'source': 'VARCHAR'}"
    cols = ", ".join(f'CAST("{c}" AS {_sql_type(t)}) AS "{c}"' for c, t in schema.items())
    con.execute(
        f"CREATE OR REPLACE VIEW {qname} AS SELECT {cols} FROM read_parquet('{glob}', "
        f"hive_partitioning = true, hive_types = {hive_types}, union_by_name = true)"
    )
    return name
