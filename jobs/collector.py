"""C35: RailRadar live collector (quota-aware, 24/7).

    PYTHONIOENCODING=utf-8 uv run python jobs/collector.py [--lake data/lake] [--once] [--dry-run]

  (default)   loop forever: board sweeps of the hubs every 10 min in active IST hours, an
              exceptions sweep every hour, all within the daily / monthly budget
  --once      run a single tick (whatever is due now) and exit
  --dry-run   print today's planned schedule and the budget state; calls nothing

Key: env RAILRADAR_API_KEY, or a `.env` file in the project root (KEY=VALUE lines; the
environment wins). Without a key the collector exits 2 (--dry-run still works).
Config overrides: TLE_LIVE_HUBS, TLE_LIVE_BOARD_MIN, TLE_LIVE_EXCEPTIONS_MIN,
TLE_LIVE_DAILY_BUDGET, TLE_LIVE_DETAIL_CAP, TLE_LIVE_MONTHLY_RESERVE.
Budget state (no secrets): data/live/budget_state.json (--state to change).
Exit code: 0 OK, 2 no key / fatal.
"""
from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_STATE = "data/live/budget_state.json"


def load_dotenv(path: Path) -> list[str]:
    """Minimal .env reader: KEY=VALUE, `export ` prefix, # comments, quotes. Env wins.
    Returns the names it set (never the values)."""
    if not path.is_file():
        return []
    set_names = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        name, _, value = line.partition("=")
        name, value = name.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        if name and name not in os.environ:
            os.environ[name] = value
            set_names.append(name)
    return set_names


def make_client(key: str):
    from tle.live.client import HttpRailRadarClient  # C34; lazy so --dry-run needs nothing
    try:
        return HttpRailRadarClient(api_key=key)
    except TypeError:
        return HttpRailRadarClient(key)


def dry_run(config, budget, now: datetime, key_configured: bool) -> None:
    from tle.core.timeutil import IST
    from tle.live.budget import next_board_slot, planned_day

    plan = planned_day(config)
    st = budget.status(now)
    print(f"RailRadar collector dry run  now={now.astimezone(IST):%Y-%m-%d %H:%M} IST")
    print(f"  key configured : {'yes' if key_configured else 'NO (set RAILRADAR_API_KEY)'}")
    print(f"  hubs           : {', '.join(config.hubs)}  (station_live hours={config.board_hours})")
    print(f"  active window  : {config.active_from_ist}-{config.active_to_ist} IST "
          f"({plan['active_minutes']} min)")
    print(f"  board interval : {st['board_interval_min']:g} min (base {config.board_every_min:g})")
    print(f"  plan / day     : boards {plan['board_slots']} slots x {len(config.hubs)} = "
          f"{plan['board_calls']}, exceptions {plan['exceptions_calls']}, "
          f"detail cap {plan['detail_cap']}")
    print(f"  caps / day     : total {config.daily_budget}, board+exceptions "
          f"{plan['non_detail_cap']}, detail {config.detail_daily_cap}; "
          f"worst case {plan['max_calls_day']}/day = {plan['max_calls_31d']}/31 days")
    print(f"  monthly reserve: stop at remaining_month <= {config.reserve}")
    print(f"  budget today   : used {st['used_today']} (detail {st['detail_used_today']}), "
          f"errors {st['errors_today']}, remaining_month {st['remaining_month']}, "
          f"exhausted {st['exhausted']}")
    nxt = st["next_board_at"]
    print(f"  next board     : {datetime.fromisoformat(nxt).astimezone(IST):%H:%M} IST" if nxt
          else "  next board     : none (budget exhausted)")
    # the current slot (due now if active) and the next few planned slots
    from tle.live.budget import in_active_hours
    slots, t = (["now"] if in_active_hours(now, config) else []), now
    while len(slots) < 6:
        t = next_board_slot(t, st["board_interval_min"], config)
        slots.append(f"{t.astimezone(IST):%H:%M}")
    print(f"  upcoming slots : {' '.join(slots)} ...")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--lake", default="data/lake")
    ap.add_argument("--state", default=DEFAULT_STATE, help="budget state JSON (no secrets)")
    ap.add_argument("--once", action="store_true", help="one tick, then exit")
    ap.add_argument("--dry-run", action="store_true", help="print plan + budget; no calls")
    ap.add_argument("--poll-s", type=float, default=20.0)
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        stream=sys.stdout)
    from tle.live.budget import DailyBudget
    from tle.live.collector import Collector
    from tle.live.contract import ENV_KEY, LiveConfig

    load_dotenv(ROOT / ".env")
    key = os.environ.get(ENV_KEY, "").strip()
    config = LiveConfig.from_env()
    state = Path(args.state)
    if not state.is_absolute():
        state = ROOT / state
    budget = DailyBudget(config, state)
    now = datetime.now(UTC)

    if args.dry_run:
        dry_run(config, budget, now, bool(key))
        return 0
    if not key:
        print(f"No RailRadar API key: set {ENV_KEY} in the environment or in {ROOT / '.env'}.\n"
              "Get a sandbox key at railradar.in; see docs/live-mode-plan.md.", file=sys.stderr)
        return 2

    lake = Path(args.lake)
    if not lake.is_absolute():
        lake = ROOT / lake
    collector = Collector(make_client(key), budget, lake, config, secrets=(key,))

    if args.once:
        out = collector.tick()
        h = collector.health()
        print(f"tick: {out}")
        print(f"health: calls={h['calls']} errors={h['errors']} budget={h['budget']}")
        return 0

    stop = threading.Event()

    def _stop(signum, _frame):
        collector.log(f"signal {signum}: stopping")
        stop.set()

    signal.signal(signal.SIGINT, _stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _stop)
    collector.run_forever(stop, poll_s=args.poll_s)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
