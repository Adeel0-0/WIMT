"""End-to-end: CLI ingest -> validate -> lake -> audit, on small fixtures."""
from pathlib import Path

import pytest

from tests.test_pjay import FILE_DATE, ROWS_LIVE, write
from tle.cli import lake_batch, main
from tle.lake import read_manifest, scan

FIX = Path(__file__).parent / "fixtures"


def _counts(lake, source):
    return {t: scan(lake, t, sources=[source]).collect().height
            for t in ("schedule_rev", "observation", "actual", "exception")}


def test_pjay_live_split_files_merge_and_rerun_is_idempotent(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    lake = tmp_path / "lake"
    half = len(ROWS_LIVE) // 2
    # One service date spread over two daily files (runs finishing on different days).
    write(raw / f"{FILE_DATE.isoformat()}.parquet", ROWS_LIVE[:half])
    write(raw / "2026-11-21.parquet", ROWS_LIVE[half:])

    assert main(["ingest", "pjay", "--variant", "pjay_live",
                 "--path", str(raw / f"{FILE_DATE.isoformat()}.parquet"), "--lake", str(lake)]) == 0
    first = _counts(lake, "pjay_live")
    assert main(["ingest", "pjay", "--variant", "pjay_live",
                 "--path", str(raw / "2026-11-21.parquet"), "--lake", str(lake)]) == 0
    both = _counts(lake, "pjay_live")
    assert both["actual"] > first["actual"]  # second file added, did not erase

    # Whole directory again: nothing new, nothing duplicated.
    assert main(["ingest", "pjay", "--variant", "pjay_live", "--path", str(raw), "--lake", str(lake)]) == 0
    assert _counts(lake, "pjay_live") == both

    assert (lake / "audit" / "pjay_live.md").exists()
    assert "ingest:pjay_live" in read_manifest(lake)

    # Chunked ingest of the directory gives the same lake contents.
    lake2 = tmp_path / "lake2"
    assert main(["ingest", "pjay", "--variant", "pjay_live", "--path", str(raw),
                 "--lake", str(lake2), "--chunk-files", "1"]) == 0
    assert _counts(lake2, "pjay_live") == both


@pytest.mark.parametrize("kind,path,source", [
    ("iitkgp", FIX / "iitkgp_archive", "iitkgp"),
    ("datameet", FIX / "datameet_railways", "datameet"),
])
def test_static_sources_ingest(tmp_path, kind, path, source):
    lake = tmp_path / "lake"
    assert main(["ingest", kind, "--path", str(path), "--lake", str(lake)]) == 0
    assert scan(lake, "station", sources=[source]).collect().height > 0
    assert (lake / "audit" / f"{source}.md").exists()


def test_lake_audit_command(tmp_path):
    lake = tmp_path / "lake"
    main(["ingest", "iitkgp", "--path", str(FIX / "iitkgp_archive"), "--lake", str(lake)])
    assert lake_batch(lake, "iitkgp").get("schedule_rev").height > 0
    out = tmp_path / "report.md"
    assert main(["audit", "--source", "iitkgp", "--lake", str(lake), "--out", str(out)]) == 0
    assert out.read_text(encoding="utf-8").strip()
