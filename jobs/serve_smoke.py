"""C15 real-lake smoke check (not a unit test): warm-up, RAM, latency of the LakeEngine.

    PYTHONIOENCODING=utf-8 POLARS_MAX_THREADS=6 uv run python jobs/serve_smoke.py

Measures at 2026-11-20T15:30Z on BZA_CORRIDOR: warm-up, run_view, corridor_runs, stop_history,
station_board, explain, hold; prints one full RunView JSON for a running train. The ledger is
written to a scratch dir (not the lake) unless --ledger-root is given.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import tempfile
import time
from datetime import datetime

from tle.serve.contract import BZA_CORRIDOR
from tle.serve.engine import LakeEngine


def _rss_mb() -> float | None:
    try:
        import psutil  # optional
        return psutil.Process(os.getpid()).memory_info().rss / 1e6
    except Exception:
        try:
            import ctypes
            from ctypes import wintypes

            class PMC(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                            ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                            ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]
            c = PMC()
            c.cb = ctypes.sizeof(PMC)
            k32 = ctypes.WinDLL("kernel32")
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            psapi = ctypes.WinDLL("psapi")
            psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
            psapi.GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(c), c.cb)
            return c.PeakWorkingSetSize / 1e6
        except Exception:
            return None


def timed(fn, n=5):
    ts, out = [], None
    for _ in range(n):
        t = time.perf_counter()
        out = fn()
        ts.append((time.perf_counter() - t) * 1000)
    return out, ts


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--lake", default="data/lake")
    p.add_argument("--at", default="2026-11-20T15:30:00+00:00")
    p.add_argument("--ledger-root", default=None)
    p.add_argument("--json-out", default=None)
    a = p.parse_args(argv)
    at = datetime.fromisoformat(a.at.replace("Z", "+00:00"))
    root = a.ledger_root or tempfile.mkdtemp(prefix="c15_ledger_")
    t0 = time.perf_counter()
    eng = LakeEngine(a.lake, ledger_root=root)
    warm = time.perf_counter() - t0
    print(f"warm-up {warm:.1f}s, peak RSS {_rss_mb() or float('nan'):.0f} MB")

    runs, ts = timed(lambda: eng.corridor_runs(BZA_CORRIDOR, at), 1)
    print(f"corridor_runs (cold) {ts[0]:.0f} ms, {len(runs)} runs")
    # distinct instants (no result cache hits); the per-minute next-ETA cache is warm for later ones
    tl = []
    for k in range(5):
        t = time.perf_counter()
        eng.corridor_runs(BZA_CORRIDOR, at.replace(second=k * 7 + 1))
        tl.append((time.perf_counter() - t) * 1000)
    print(f"corridor_runs (new instants, same minute) median {statistics.median(tl):.0f} ms max {max(tl):.0f}")
    t = time.perf_counter()
    eng.corridor_runs(BZA_CORRIDOR, at.replace(minute=at.minute + 1))
    print(f"corridor_runs (next minute) {(time.perf_counter() - t) * 1000:.0f} ms")

    # a running train with a model forecast
    pick = None
    for r in runs:
        if r.next_eta is not None and r.tier == "FRESH":
            pick = r
            break
    pick = pick or runs[0]
    rv, ts = timed(lambda: eng.run_view(pick.run_id, at))
    print(f"run_view {pick.run_id}: median {statistics.median(ts):.0f} ms (cold {ts[0]:.0f})")
    nxt = next(s for s in rv.stops if s.status == "next")
    hist, ts = timed(lambda: eng.stop_history(pick.run_id, nxt.seq, at))
    print(f"stop_history seq {nxt.seq}: median {statistics.median(ts):.0f} ms, {len(hist)} points")
    board, ts = timed(lambda: eng.station_board("BZA", at, 120))
    print(f"station_board BZA: median {statistics.median(ts):.0f} ms, {len(board)} rows")
    ev, ts = timed(lambda: eng.explain(nxt.forecast.fc_id))
    print(f"explain: median {statistics.median(ts):.0f} ms; top: "
          + ", ".join(f"{c.feature}={c.minutes:+.1f}" for c in ev.contributions[:4]))
    try:
        hrun = next((r for r in runs if r.to_station == "BZA"), pick)
        hr, ts = timed(lambda: eng.hold(BZA_CORRIDOR, at, hrun.run_id, "BZA", 15), 1)
        print(f"hold {hrun.run_id} at BZA +15: {ts[0]:.0f} ms, {len(hr)} rows; first: "
              + (hr[0].model_dump_json() if hr else "-"))
    except (ValueError, KeyError) as e:
        print("hold:", e)
    # worst case stop_history: the running run with the most usable evidence events
    best = max((r for r in eng.state.runs if eng.state.evidence_index(r, int(at.timestamp() * 1000)) is not None
                and eng.run_view(r, at).status == "running"),
               key=lambda r: len(eng.state.evidence_rows(r, int(at.timestamp() * 1000))), default=None)
    if best:
        rv2 = eng.run_view(best, at)
        last = [s for s in rv2.stops if s.forecast is not None][-1]
        h2, ts = timed(lambda: eng.stop_history(best, last.seq, at), 3)
        print(f"stop_history worst case {best} seq {last.seq}: median {statistics.median(ts):.0f} ms, "
              f"{len(h2)} points")
        _, ts = timed(lambda: eng.run_view(best, at), 3)
        print(f"run_view worst case {best} ({len(rv2.stops)} stops): median {statistics.median(ts):.0f} ms")
    files = eng.flush_ledger()
    print(f"ledger rows {len(eng.ledger)}, files {len(files)} under {root}")
    print(f"peak RSS {_rss_mb() or float('nan'):.0f} MB")
    js = rv.model_dump_json(indent=1)
    if a.json_out:
        open(a.json_out, "w", encoding="utf-8").write(js)
    print(json.dumps(json.loads(js), indent=1)[:6000])
    print(ev.model_dump_json(indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
