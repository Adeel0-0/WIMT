"""Demo rehearsal checker: every beat in docs/DEMO.md, asserted against a running API.

    uv run python jobs/demo_check.py --base http://127.0.0.1:8000

Start the API first with the real lake engine:
    uv run python -m tle.api --engine lake          # (or --port 8010 for a private copy)

Each check asks the API the same question the presenter will click through, at the same
replay instant, and compares the answer with the fact written in docs/DEMO.md (with small
tolerances). Prints a PASS/FAIL table and exits 1 on any FAIL. Read-only: the only POSTs are
the hold scenario, the connection assessment (both pure computations) and one chat message.

`--chat skip` leaves out the chat check. With ANTHROPIC_API_KEY set on the server, the chat
check makes ONE real Claude call (a few US cents); without it the server must answer 503.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

IST = timedelta(hours=5, minutes=30)
DAY = "2026-11-20"  # held-out test day used for the whole demo
CORRIDOR = ["NDD", "TDD", "EE", "BZA", "TEL", "BPP", "CLX", "OGL"]


def ist(hhmm: str, day: str = DAY) -> datetime:
    """'20:34' IST on the demo day -> aware UTC datetime."""
    return datetime.fromisoformat(f"{day}T{hhmm}:00").replace(tzinfo=UTC) - IST


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


def hm(dt: datetime | None) -> str:
    return "-" if dt is None else (dt.astimezone(UTC) + IST).strftime("%H:%M:%S")


def mins(a: datetime, b: datetime) -> float:
    return (a - b).total_seconds() / 60


# --------------------------------------------------------------------------------------
@dataclass
class Row:
    beat: str
    check: str
    expected: str
    got: str
    ok: bool


class Checker:
    def __init__(self, base: str, timeout: float):
        self.base = base.rstrip("/") + "/api/v1"
        self.root = base.rstrip("/")
        self.timeout = timeout
        self.rows: list[Row] = []

    # -- http ---------------------------------------------------------------------------
    def req(self, method: str, path: str, body: dict | None = None, *, root: bool = False):
        url = (self.root if root else self.base) + path
        data = None if body is None else json.dumps(body).encode()
        r = urllib.request.Request(url, data=data, method=method,
                                   headers={"content-type": "application/json"} if data else {})
        try:
            with urllib.request.urlopen(r, timeout=self.timeout) as resp:
                raw = resp.read()
                ctype = resp.headers.get("content-type", "")
                return resp.status, (json.loads(raw) if "json" in ctype else raw.decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                return e.code, json.loads(raw)
            except ValueError:
                return e.code, raw.decode("utf-8", "replace")

    def get(self, path: str):
        code, body = self.req("GET", path)
        if code != 200:
            raise RuntimeError(f"GET {path} -> {code} {str(body)[:200]}")
        return body

    def run_view(self, run_id: str, at: datetime) -> dict:
        return self.get(f"/runs/{urllib.parse.quote(run_id, safe='')}?at={iso(at)}")

    @staticmethod
    def stop(view: dict, station: str) -> dict:
        for s in view["stops"]:
            if s["station"] == station:
                return s
        raise KeyError(f"{view['run_id']} has no stop {station}")

    # -- recording ----------------------------------------------------------------------
    def add(self, beat: str, check: str, expected: str, got: str, ok: bool) -> bool:
        self.rows.append(Row(beat, check, expected, got, bool(ok)))
        return bool(ok)

    def near(self, beat: str, check: str, want: datetime, got: datetime | None, tol_min: float) -> bool:
        ok = got is not None and abs(mins(got, want)) <= tol_min
        return self.add(beat, check, f"{hm(want)[:5]} ±{tol_min:g}m", hm(got), ok)

    def guard(self, beat: str, check: str, fn) -> None:
        """Run one beat; an exception becomes a FAIL row instead of aborting the rehearsal."""
        try:
            fn()
        except Exception as e:  # noqa: BLE001 - rehearsal tool: report, keep going
            self.add(beat, check, "no error", f"{type(e).__name__}: {str(e)[:90]}", False)


# --------------------------------------------------------------------------------------
# The facts below are the ones written in docs/DEMO.md. If the model or lake changes,
# rerun this script; a FAIL means the cue sheet must be re-verified before presenting.

def beat0_ready(c: Checker, allow_fake: bool) -> None:
    code, body = c.req("GET", "/readyz")
    eng = body.get("engine") if isinstance(body, dict) else None
    c.add("0 setup", "readyz engine", "LakeEngine", f"{code} {eng}",
          code == 200 and (eng == "LakeEngine" or (allow_fake and eng is not None)))
    info = c.get("/replay/info")
    # Replay window = the CURRENT champion's held-out test days (models/CHAMPION.json card).
    # lgbm_q_r20261127 (promoted 2026-11-27): holdout 2026-11-18..24, which contains the demo day.
    c.add("0 setup", "replay window (held-out test days)", "2026-11-18..2026-11-24",
          f"{info['first_day']}..{info['last_day']}",
          info["first_day"] <= "2026-11-20" <= info["last_day"]
          and (info["first_day"], info["last_day"]) == ("2026-11-18", "2026-11-24"))
    c.add("0 setup", "replay opens at", "20:30 IST 2026-11-20",
          f"{hm(parse(info['default_start']))} {(parse(info['default_start']) + IST).date()}",
          parse(info["default_start"]) == ist("20:30"))
    code, page = c.req("GET", "/", root=True)
    c.add("0 setup", "web UI served at /", "200 html", f"{code}",
          code == 200 and isinstance(page, str) and "<html" in page.lower())


def beat1_12712(c: Checker) -> None:
    run = c.get(f"/runs/find?train_no=12712&date={DAY}")["run_id"]
    c.add("1 forecast", "find 12712 Pinakini", f"12712:{DAY}", run, run == f"12712:{DAY}")
    actual = ist("21:33")

    # 20:34 IST: last report is BPP departure 20:14, 20 min old -> AGING
    v = c.run_view(run, ist("20:34"))
    ev = v["evidence"] or {}
    c.add("1 forecast", "20:34 evidence", "DEP BPP, AGING",
          f"{ev.get('event')} {ev.get('station')}, {v['tier']}",
          ev.get("station") == "BPP" and ev.get("event") == "DEP" and v["tier"] == "AGING")
    s = c.stop(v, "BZA")
    f = s["forecast"] or {}
    c.add("1 forecast", "20:34 BZA actual hidden", "actual_arr null", str(s["actual_arr"]),
          s["actual_arr"] is None)
    c.near("1 forecast", "20:34 BZA model ETA", ist("21:40"), parse(f.get("eta")), 2)
    c.near("1 forecast", "20:34 BZA carry-forward", ist("22:09"), parse(f.get("carry_forward")), 1)
    w = f.get("window") or {}
    c.near("1 forecast", "20:34 BZA window hi (AGING, wider)", ist("21:55"), parse(w.get("hi")), 2)

    # 20:45 IST: NDO reports landed (arr 20:33 avail 20:35, dep 20:35 avail 20:37) -> FRESH
    v = c.run_view(run, ist("20:45"))
    ev = v["evidence"] or {}
    c.add("2 revision", "20:45 evidence", "DEP NDO, FRESH",
          f"{ev.get('event')} {ev.get('station')}, {v['tier']}",
          ev.get("station") == "NDO" and ev.get("event") == "DEP" and v["tier"] == "FRESH")
    f = c.stop(v, "BZA")["forecast"] or {}
    w = f.get("window") or {}
    eta, lo, hi, cf = (parse(f.get("eta")), parse(w.get("lo")), parse(w.get("hi")),
                       parse(f.get("carry_forward")))
    c.near("2 revision", "20:45 BZA model ETA", ist("21:39"), eta, 2)
    c.near("2 revision", "20:45 BZA window lo", ist("21:30"), lo, 2)
    c.near("2 revision", "20:45 BZA window hi", ist("21:51"), hi, 2)
    c.near("2 revision", "20:45 BZA carry-forward", ist("22:10"), cf, 1)
    c.add("2 revision", "window contains actual 21:33", "lo <= 21:33 <= hi",
          f"{hm(lo)}..{hm(hi)}", lo is not None and hi is not None and lo <= actual <= hi)
    c.add("2 revision", "model closer than carry-forward", "abs(eta-act) < abs(cf-act)",
          f"{abs(mins(eta, actual)):.1f} vs {abs(mins(cf, actual)):.1f} min",
          eta is not None and cf is not None and abs(mins(eta, actual)) < abs(mins(cf, actual)))
    reasons = " / ".join(f.get("reasons") or [])
    c.add("2 revision", "reason names recovery before BZA", "'usually gains'", reasons[:60],
          "usually gains" in reasons)

    ex = c.get(f"/forecasts/{urllib.parse.quote(f['fc_id'], safe='')}/explain")
    top = (ex.get("contributions") or [{}])[0]
    c.add("2 revision", "explain: top contribution", "hist_delta_med < 0",
          f"{top.get('feature')} {top.get('minutes')}",
          top.get("feature") == "hist_delta_med" and (top.get("minutes") or 0) < 0)
    c.add("2 revision", "explain carries 'not causes' note", "note present",
          (ex.get("note") or "")[:40], "not confirmed causes" in (ex.get("note") or ""))

    # Reveal: once the arrival is reported (21:33, usable 21:35) the actual shows.
    s = c.stop(c.run_view(run, ist("22:00")), "BZA")
    c.near("3 reveal", "22:00 BZA actual arrival", actual, parse(s["actual_arr"]), 0.5)


def beat3_stale_12704(c: Checker) -> None:
    run = f"12704:{DAY}"
    want = [("20:40", "FRESH"), ("20:55", "AGING"), ("21:20", "STALE"), ("21:35", "DARK")]
    got = []
    for t, _ in want:
        v = c.run_view(run, ist(t))
        got.append(v["tier"])
    c.add("3 stale", "12704 tier ladder 20:40/20:55/21:20/21:35", "/".join(w for _, w in want),
          "/".join(got), got == [w for _, w in want])
    v = c.run_view(run, ist("21:20"))
    ev = v["evidence"] or {}
    c.add("3 stale", "21:20 last report", "DEP GNT 20:31, ~49 min old",
          f"{ev.get('event')} {ev.get('station')} {hm(parse(ev.get('at')))[:5]}, {ev.get('age_min')} min",
          ev.get("station") == "GNT" and abs((ev.get("age_min") or 0) - 49) <= 1)
    f = c.stop(v, "BZA")["forecast"] or {}
    w = f.get("window") or {}
    c.near("3 stale", "21:20 BZA ETA (STALE, kept)", ist("21:33"), parse(f.get("eta")), 2)
    width = mins(parse(w["hi"]), parse(w["lo"])) if w else -1
    c.add("3 stale", "21:20 BZA window stays wide", "width >= 18 min", f"{width:.1f} min", width >= 18)
    f = c.stop(c.run_view(run, ist("21:35")), "BZA")["forecast"] or {}
    c.add("3 stale", "21:35 DARK: ETA withdrawn", "eta null, window null, cf shown",
          f"eta={f.get('eta')} window={f.get('window')} cf={hm(parse(f.get('carry_forward')))[:5]}",
          f.get("eta") is None and f.get("window") is None and f.get("carry_forward") is not None)
    v = c.run_view(run, ist("21:45"))
    s = c.stop(v, "BZA")
    c.add("3 stale", "21:45 back to FRESH, arrival shown", "FRESH, arr 21:39",
          f"{v['tier']}, arr {hm(parse(s['actual_arr']))[:5]}",
          v["tier"] == "FRESH" and parse(s["actual_arr"]) == ist("21:39"))


def beat_hold(c: Checker) -> None:
    code, rows = c.req("POST", "/scenarios/hold", {
        "stations": CORRIDOR, "at": iso(ist("21:00")), "run_id": f"12704:{DAY}",
        "station": "BZA", "minutes": 15})
    c.add("2 network", "hold 12704 @BZA 15 min", "200", str(code), code == 200)
    if code != 200:
        return
    at_bza = {r["run_id"].split(":")[0]: r for r in rows if r["station"] == "BZA" and r["event"] == "DEP"}
    held = at_bza.get("12704", {})
    c.add("2 network", "held train delta", "12704 +15 (hold)",
          f"{held.get('delta_min')} ({held.get('binding_constraint')})",
          held.get("delta_min") == 15 and held.get("binding_constraint") == "hold")
    for tn, d, by in (("20806", 15, "12704"), ("07027", 10, "20806")):
        r = at_bza.get(tn, {})
        c.add("2 network", f"knock-on {tn} BZA DEP", f"+{d} headway behind {by}",
              f"{r.get('delta_min')} {r.get('binding_constraint')} {str(r.get('binding_run_id')).split(':')[0]}",
              (r.get("delta_min") or 0) > 0 and abs((r.get("delta_min") or 0) - d) <= 1
              and r.get("binding_constraint") == "headway"
              and str(r.get("binding_run_id")).startswith(by))
    c.add("2 network", "every row hypothetical", "all True",
          str(all(r.get("hypothetical") for r in rows)), all(r.get("hypothetical") for r in rows))


def beat_connection(c: Checker) -> None:
    code, v = c.req("POST", "/connections/assess", {
        "inbound_run_id": f"17215:{DAY}", "outbound_run_id": f"12704:{DAY}",
        "station": "BZA", "walk_min": 10, "at": iso(ist("21:00"))})
    c.add("2 connection", "17215 -> 12704 @BZA, 21:00", "200", str(code), code == 200)
    if code != 200:
        return
    # Policy (tle/rider/policy.py): margins say at_risk; 23/25 paired history lifts it to tight.
    c.add("2 connection", "label / basis", "tight / paired_history",
          f"{v['label']} / {v['basis']}", v["label"] == "tight" and v["basis"] == "paired_history")
    rate, n = v.get("paired_success_rate"), v.get("paired_n")
    c.add("2 connection", "paired history", "23/25 = 0.92",
          f"{rate} of {n}", n == 25 and rate is not None and abs(rate - 0.92) <= 0.01)
    c.add("2 connection", "margins worst / best", "-14.9 / +15.0 ±2",
          f"{v['margin_worst_min']} / {v['margin_best_min']}",
          abs(v["margin_worst_min"] + 14.9) <= 2 and abs(v["margin_best_min"] - 15.0) <= 2)
    dep_hi = parse(v["outbound_dep_hi"])
    c.near("2 connection", "outbound window hi", ist("21:48"), dep_hi, 1)
    # What actually happened (shown only after the reveal):
    arr = parse(c.stop(c.run_view(f"17215:{DAY}", ist("23:00")), "BZA")["actual_arr"])
    dep = parse(c.stop(c.run_view(f"12704:{DAY}", ist("23:00")), "BZA")["actual_dep"])
    c.near("3 reveal", "17215 actual BZA arrival", ist("21:26"), arr, 0.5)
    c.near("3 reveal", "12704 actual BZA departure", ist("21:51"), dep, 0.5)
    if arr and dep and dep_hi:
        spare = mins(dep, arr) - 10
        c.add("3 reveal", "made it; 12704 left after its window", "spare 15 min; dep 3 min past hi",
              f"spare {spare:.0f} min; {mins(dep, dep_hi):+.0f} min vs hi",
              abs(spare - 15) <= 1 and 2 <= mins(dep, dep_hi) <= 4)


def beat_error_case(c: Checker) -> None:
    """The published bad case (docs/DEMO.md, 'Error case'): 20708 Vande Bharat, RJY -> EE."""
    run = f"20708:{DAY}"
    v = c.run_view(run, ist("16:55"))
    f = c.stop(v, "EE")["forecast"] or {}
    w = f.get("window") or {}
    ev = v["evidence"] or {}
    c.add("4 error case", "16:55 20708 evidence", "DEP RJY 16:53, FRESH",
          f"{ev.get('event')} {ev.get('station')} {hm(parse(ev.get('at')))[:5]}, {v['tier']}",
          ev.get("station") == "RJY" and v["tier"] == "FRESH")
    eta, hi, cf = parse(f.get("eta")), parse(w.get("hi")), parse(f.get("carry_forward"))
    c.near("4 error case", "16:55 EE model ETA", ist("17:57"), eta, 2)
    c.near("4 error case", "16:55 EE window hi", ist("18:07"), hi, 2)
    c.near("4 error case", "16:55 EE carry-forward", ist("18:07"), cf, 1)
    f = c.stop(c.run_view(run, ist("18:00")), "EE")["forecast"] or {}
    c.add("4 error case", "18:00 DARK: ETA withdrawn", "eta null, cf 18:07",
          f"eta={f.get('eta')} cf={hm(parse(f.get('carry_forward')))[:5]} {f.get('tier')}",
          f.get("eta") is None and f.get("tier") == "DARK")
    act = parse(c.stop(c.run_view(run, ist("19:00")), "EE")["actual_arr"])
    c.near("4 error case", "EE actual arrival", ist("18:42"), act, 0.5)
    c.add("4 error case", "miss: actual past window hi", "~35 min past hi",
          f"{mins(act, hi):+.1f} min" if act and hi else "-", bool(act and hi and 30 <= mins(act, hi) <= 40))
    c.add("4 error case", "model worse than carry-forward here", "abs(eta-act) > abs(cf-act)",
          f"{abs(mins(eta, act)):.0f} vs {abs(mins(cf, act)):.0f} min" if act and eta and cf else "-",
          bool(act and eta and cf and abs(mins(eta, act)) > abs(mins(cf, act))))
    v = c.run_view(run, ist("18:50"))
    f = c.stop(v, "BZA")["forecast"] or {}
    w = f.get("window") or {}
    bza = parse(c.stop(c.run_view(run, ist("20:00")), "BZA")["actual_arr"])
    lo, hi = parse(w.get("lo")), parse(w.get("hi"))
    c.add("4 error case", "after EE report: BZA window holds actual", "19:22-19:39 holds 19:25",
          f"{hm(lo)[:5]}-{hm(hi)[:5]} vs {hm(bza)[:5]}", bool(lo and hi and bza and lo <= bza <= hi))


def beat_scoreboard(c: Checker) -> None:
    sb = c.get("/scoreboard")
    rows = {r["model"]: r for r in sb["tables"]["Overall (test)"]["rows"]}
    lg, cf = rows["lgbm_q"], rows["carry_forward"]
    c.add("4 scoreboard", "test forecasts / runs", "1,893,489 / 15,592",
          f"{lg['n']:,} / {lg['n_runs']:,}", lg["n"] == 1893489 and lg["n_runs"] == 15592)
    c.add("4 scoreboard", "MAE model vs carry-forward", "8.83 vs 13.99 ±0.05",
          f"{lg['mae']:.2f} vs {cf['mae']:.2f}", abs(lg["mae"] - 8.83) <= 0.05 and abs(cf["mae"] - 13.99) <= 0.05)
    c.add("4 scoreboard", "80% window coverage (all)", "79.7% (78-82%)",
          f"{lg['coverage']:.1%}", 0.78 <= lg["coverage"] <= 0.82)
    paired = sb["tables"]["LightGBM vs carry-forward (paired, bootstrap by day)"]["rows"]
    c.add("4 scoreboard", "paired CI < 0 in every horizon", "5/5 buckets",
          f"{sum(r['ci_hi'] < 0 for r in paired)}/{len(paired)}",
          len(paired) == 5 and all(r["ci_hi"] < 0 for r in paired))
    cov = sb["tables"]["Window coverage by freshness and horizon"]["rows"]
    lo_c, hi_c = min(r["empirical"] for r in cov), max(r["empirical"] for r in cov)
    c.add("4 scoreboard", "coverage per freshness x horizon", "15 cells in 78-82%",
          f"{len(cov)} cells {lo_c:.1%}..{hi_c:.1%}", len(cov) == 15 and lo_c >= 0.78 and hi_c <= 0.82)
    ls = {r["evidence_age_min"]: r for r in sb["lag_stress"]}
    a30 = ls.get(30.0, {})
    c.add("4 scoreboard", "stress test v2 coverage at 30-min age", "79.2% (>=78%)",
          f"{a30.get('coverage_lgbm_q', 0):.1%}", a30.get("coverage_lgbm_q", 0) >= 0.78)


def beat_chat(c: Checker) -> None:
    code, body = c.req("POST", "/chat", {
        "messages": [{"role": "user", "content": "When will 12712 reach Vijayawada?"}],
        "at": iso(ist("20:45"))})
    detail = body.get("detail", "") if isinstance(body, dict) else str(body)
    if code == 503:
        c.add("Q&A chat", "chat without key", "503 naming ANTHROPIC_API_KEY", f"503 {detail[:45]}",
              "ANTHROPIC_API_KEY" in detail)
    else:
        reply = body.get("reply", "") if isinstance(body, dict) else ""
        c.add("Q&A chat", "chat with key", "200 + reply", f"{code} {reply[:45]!r}",
              code == 200 and bool(reply.strip()))


def render(rows: list[Row]) -> str:
    head = ("#", "beat", "check", "expected", "got", "result")
    data = [(str(i), r.beat, r.check, r.expected, r.got, "PASS" if r.ok else "FAIL")
            for i, r in enumerate(rows, 1)]
    w = [max(len(h), *(len(d[k]) for d in data)) for k, h in enumerate(head)]
    line = lambda cells: "| " + " | ".join(c.ljust(w[k]) for k, c in enumerate(cells)) + " |"  # noqa: E731
    out = [line(head), "|" + "|".join("-" * (x + 2) for x in w) + "|"]
    out += [line(d) for d in data]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--base", default="http://127.0.0.1:8000")
    p.add_argument("--timeout", type=float, default=60.0)
    p.add_argument("--chat", choices=["auto", "skip"], default="auto")
    p.add_argument("--allow-fake", action="store_true", help="do not fail on a non-lake engine")
    a = p.parse_args(argv)

    c = Checker(a.base, a.timeout)
    t0 = time.time()
    try:
        c.req("GET", "/healthz")
    except OSError as e:
        print(f"API not reachable at {a.base}: {e}\nStart it: uv run python -m tle.api --engine lake")
        return 1
    c.guard("0 setup", "ready / replay info", lambda: beat0_ready(c, a.allow_fake))
    c.guard("1 forecast", "12712 Pinakini -> BZA", lambda: beat1_12712(c))
    c.guard("2 network", "hold scenario", lambda: beat_hold(c))
    c.guard("2 connection", "17215 -> 12704", lambda: beat_connection(c))
    c.guard("3 stale", "12704 goes quiet", lambda: beat3_stale_12704(c))
    c.guard("4 error case", "20708 at EE", lambda: beat_error_case(c))
    c.guard("4 scoreboard", "scoreboard", lambda: beat_scoreboard(c))
    if a.chat != "skip":
        c.guard("Q&A chat", "chat", lambda: beat_chat(c))

    print(render(c.rows))
    n_fail = sum(not r.ok for r in c.rows)
    print(f"\n{len(c.rows) - n_fail}/{len(c.rows)} PASS, {n_fail} FAIL "
          f"against {a.base} in {time.time() - t0:.1f} s")
    return 1 if n_fail else 0


if __name__ == "__main__":
    sys.exit(main())
