"""C25: daily pipeline — sync -> audit -> prospective -> drift -> notify.

    PYTHONIOENCODING=utf-8 POLARS_MAX_THREADS=6 uv run python jobs/daily.py [--dry-run] [--skip-sync]

  sync         list hf://datasets/pjay-in/indian-railways-delays/data, ingest only new/changed
               daily files (validate, merge, quarantine, manifest)          tle.ops.sync
  audit        tle.audit report over the service dates the sync touched
               -> data/lake/audit/pjay_live-daily.md
  live_score   score yesterday's LIVE ledger forecasts against the new NTES actuals
               -> reports/live/ (tle.ops.live_score; guarded: never fails the job)
  prospective  score complete, never-used service dates with the champion (CHAMPION.json),
               seqnet challenger and baselines -> reports/prospective/      tle.ops.prospective
  drift        coverage / MAE vs carry-forward / null rates / source lag / quarantine
  notify       reports/prospective/last_status.json (+ Telegram only if configured)

--dry-run: list what would be ingested and scored; no lake / report writes, no sends.
Exit code: 0 OK, 1 WARN, 2 FAIL (also 2 if a step crashes).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

EXIT = {"OK": 0, "WARN": 1, "FAIL": 2}


def _log(msg: str) -> None:
    print(f"{datetime.now(UTC).strftime('%H:%M:%S')} {msg}", flush=True)


def audit_dates(lake: Path, source: str, dates, out: Path) -> dict:
    from tle.audit import build_audit, write_report
    from tle.cli import lake_batch
    from tle.ingest.validate import validate

    result = validate(lake_batch(lake, source, dates=list(dates)))
    a = build_audit(result)
    write_report(a, out, title=f"Daily audit: {source} service dates {min(dates)}..{max(dates)}")
    return {"report": out.as_posix(), "dates": [str(d) for d in sorted(dates)],
            "quarantined_on_reread": {t: v["quarantined"] for t, v in a.get("rows", {}).items()}}


def run(argv: list[str] | None = None, *, steps=None) -> int:
    """`steps` lets tests replace step functions: {name: callable(ctx) -> dict}."""
    p = argparse.ArgumentParser()
    p.add_argument("--lake", default="data/lake")
    p.add_argument("--source", default="pjay_live")
    p.add_argument("--url", default=None, help="override the HF data URL (or a local dir)")
    p.add_argument("--out", default="reports/prospective")
    p.add_argument("--champion-dir", default=None, help="default: models/CHAMPION.json")
    p.add_argument("--challenger-dir", default="models/seqnet_v2")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--skip-sync", action="store_true")
    p.add_argument("--live-out", default="reports/live")
    a = p.parse_args(argv)
    lake, out = Path(a.lake), Path(a.out)
    ctx: dict = {"args": vars(a), "lake": lake, "out": out, "timings": {}}

    def s_sync(c):
        from tle.ops import sync as S

        r = S.sync(lake, a.url or S.HF_URL, a.source, dry_run=a.dry_run, log=_log)
        c["sync_obj"] = r
        return r.to_dict()

    def s_audit(c):
        s = c.get("sync_obj")
        dates = getattr(s, "affected_dates", None) or []
        if a.dry_run or not dates:
            return {"skipped": "no new service dates" if not dates else "dry-run"}
        return audit_dates(lake, a.source, dates, lake / "audit" / f"{a.source}-daily.md")

    def s_live_score(c):
        # Guarded (C38): a live-scoring failure is recorded here, never raised, so it can not
        # turn the daily status into FAIL or change the exit code.
        try:
            from tle.ops import live_score as L

            s = c.get("sync_obj")
            last = getattr(s, "last_file_date", None)
            if last is None:
                from tle.ops.sync import last_file_date

                last = last_file_date(lake, a.source)
            return L.run(lake, out_dir=Path(a.live_out), last_file=last, dry_run=a.dry_run, log=_log)
        except Exception as e:  # noqa: BLE001
            _log(f"!! live_score failed (ignored): {type(e).__name__}: {e}")
            return {"error": f"{type(e).__name__}: {e}"}

    def s_prospective(c):
        from tle.ops import prospective as P

        s = c.get("sync_obj")
        return P.run(lake, source=a.source, champion_dir=Path(a.champion_dir) if a.champion_dir else None,
                     challenger_dir=Path(a.challenger_dir) if a.challenger_dir else None, out_dir=out,
                     last_file=getattr(s, "last_file_date", None), dry_run=a.dry_run, log=_log)

    def s_drift(c):
        from tle.ops import drift as D
        from tle.ops import prospective as P

        pr = c["results"].get("prospective") or {}
        champ = pr.get("champion")
        if champ is None:
            from tle.ops.promote import champion_dir

            cd = Path(a.champion_dir) if a.champion_dir else champion_dir()
            champ = json.loads((cd / "card.json").read_text(encoding="utf-8")).get("version", cd.name)
        last = pr.get("last_file_date")
        m = D.collect(scores=P.load_scores(out), champion=champ, lake=lake, sync=c.get("sync_obj"),
                      cache=out / "train_null_rates.json",
                      last_file=datetime.fromisoformat(last).date() if last else None)
        st = D.evaluate(m)
        c["metrics"] = m
        return st.to_dict()

    def s_notify(c):
        from tle.ops.notify import notify

        r = c["results"]
        drift = dict(r.get("drift") or {"status": "FAIL", "reasons": ["drift step missing"]})
        if c.get("errors"):
            drift["status"] = "FAIL"
            drift["reasons"] = [f"FAIL: step {k} crashed: {v}" for k, v in c["errors"].items()] + list(
                drift.get("reasons", []))
        status = {"drift": drift,
                  "metrics": c.get("metrics", {}),
                  "sync": {k: r.get("sync", {}).get(k) for k in ("ingested", "affected_dates",
                                                                  "last_file_date", "quarantine_rate")}
                  if r.get("sync") else None,
                  "prospective": {k: (r.get("prospective") or {}).get(k)
                                  for k in ("champion", "dates", "scored", "reports")},
                  "live_score": r.get("live_score"),
                  "errors": c.get("errors", {}), "timings": c["timings"], "dry_run": a.dry_run}
        return notify(status, out, dry_run=a.dry_run, log=_log)

    order = [("sync", s_sync), ("audit", s_audit), ("live_score", s_live_score), ("prospective", s_prospective),
             ("drift", s_drift), ("notify", s_notify)]
    if steps:
        order = [(n, steps.get(n, f)) for n, f in order]
    if a.skip_sync:
        order = [(n, f) for n, f in order if n not in ("sync", "audit")]
    ctx["results"], ctx["errors"] = {}, {}
    t_all = time.time()
    for name, fn in order:
        t0 = time.time()
        _log(f"== {name}")
        try:
            ctx["results"][name] = fn(ctx)
        except Exception as e:  # noqa: BLE001 — keep going so drift/notify still report
            if name == "live_score":   # optional step: record, never FAIL the job
                ctx["results"][name] = {"error": f"{type(e).__name__}: {e}"}
                _log(f"!! live_score failed (ignored): {ctx['results'][name]['error']}")
                ctx["timings"][name] = round(time.time() - t0, 1)
                continue
            ctx["errors"][name] = f"{type(e).__name__}: {e}"
            _log(f"!! {name} failed: {ctx['errors'][name]}")
            traceback.print_exc()
        ctx["timings"][name] = round(time.time() - t0, 1)
        _log(f"   {name} done in {ctx['timings'][name]}s")
    status = (ctx["results"].get("drift") or {}).get("status", "FAIL")
    if ctx["errors"]:
        status = "FAIL"
    _log(f"daily status {status} in {time.time() - t_all:.0f}s; timings {ctx['timings']}")
    return EXIT[status]


if __name__ == "__main__":
    raise SystemExit(run())
