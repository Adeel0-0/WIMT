"""LiveEngine: the ServeEngine for LIVE mode (card C36, Phase 8).

    eng = LiveEngine("data/lake")          # source railradar_live, days = (yesterday, today) IST
    eng.start_refresh(45)                  # background lake-tail refresh (daemon thread)
    eng.run_view(run_id, datetime.now(UTC))

How it reuses LakeEngine (tle/serve/engine.py, not edited):
  * One `LakeEngine` is built at boot (model, issuer, network graph, ledger loaded once).
  * Every state generation is a SHALLOW COPY of that engine with a fresh `LakeState` built with
    `use_available_at=True` (contract point-in-time rule: max(occurred_at + LAG, available_at)
    <= at), its own `days` / `at_min` / `at_max` and empty caches. Model, issuer, graph and the
    write-once ledger are shared between generations.
  * `refresh()` rebuilds when the railradar_live partitions for the window changed (cheap
    path/mtime/size signature) or the IST day rolled over, and swaps the generation reference
    under a lock. Each public call reads the reference ONCE, so a call never mixes two states.

Time: `at` later than now + 5 min is clamped to now (live has no future). Earlier instants
outside the loaded window raise ValueError (API -> 422) exactly like LakeEngine.
"""
from __future__ import annotations

import copy
import logging
import threading
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from tle.core.clock import Clock, WallClock
from tle.core.timeutil import IST
from tle.lake.reader import list_files
from tle.live.contract import SOURCE
from tle.serve.contract import (
    BZA_CORRIDOR, BoardRow, CorridorStation, ExplainView, HoldRow, ReplayInfo, RunSummary, RunView,
    StopForecast,
)
from tle.serve.state import LakeState, to_utc

log = logging.getLogger(__name__)
UTC = timezone.utc
FUTURE_SLACK = timedelta(minutes=5)
TABLES = ("schedule_rev", "observation", "exception")
DEFAULT_REFRESH_S = 45.0


def ist_days(now: datetime) -> tuple[date, date]:
    """(yesterday, today) as IST calendar days for the UTC instant `now`."""
    today = to_utc(now).astimezone(IST).date()
    return today - timedelta(days=1), today


def _ist_midnight_utc(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=IST).astimezone(UTC)


class LiveEngine:
    mode = "live"
    name = "live"

    def __init__(self, lake="data/lake", model_dir=None, *, source: str = SOURCE,
                 clock: Clock | None = None, hist_dir=None, ledger_root=None, log=None):
        from tle.serve.engine import LakeEngine  # noqa: PLC0415

        self.lake, self.source = Path(lake), source
        self.clock = clock or WallClock()
        self._log = log
        self._lock = threading.Lock()          # serialises refresh/rebuild
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.refreshed_at: datetime | None = None
        self.generation = 0
        days = ist_days(self.clock.now())
        # The base engine loads the model/issuer/graph/ledger once; its own state (built with the
        # replay rule) is replaced right away by a live-rule state.
        self._base = LakeEngine(self.lake, source=source, model_dir=model_dir, days=days,
                                hist_dir=hist_dir, ledger_root=ledger_root, margin_days=0, log=log)
        self.model_name = self._base.model_name
        self._sig = None
        self._cur = None
        self.refresh(force=True)

    # ================================================================ generations
    def _signature(self, days: tuple[date, date]):
        sig = [days]
        for table in TABLES:
            for f in list_files(self.lake, table, dates=days, sources=[self.source]):
                try:
                    st = f.stat()
                except OSError:
                    continue
                sig.append((str(f), st.st_mtime_ns, st.st_size))
        return tuple(sig)

    def _build(self, days: tuple[date, date]):
        state = LakeState(self.lake, self.source, days, log=self._log, use_available_at=True)
        gen = copy.copy(self._base)
        gen.state = state
        gen.days = days
        gen.at_min = _ist_midnight_utc(days[0]) - timedelta(hours=6)
        gen.at_max = _ist_midnight_utc(days[1]) + timedelta(days=3)
        _fresh_caches(gen)      # every private dict/LRU attribute (not shared objects)
        return gen

    def refresh(self, force: bool = False) -> bool:
        """Rebuild the state if the live partitions changed or the IST day rolled over.
        Returns True when a new generation was swapped in. Never raises on a bad lake read
        once a generation exists (keeps serving the previous one)."""
        with self._lock:
            days = ist_days(self.clock.now())
            sig = self._signature(days)
            if not force and sig == self._sig and self._cur is not None:
                return False
            try:
                gen = self._build(days)
            except Exception:
                if self._cur is None:
                    raise
                log.exception("live refresh failed; keeping the previous state")
                return False
            self._cur, self._sig = gen, sig
            self.generation += 1
            self.refreshed_at = self.clock.now()
            log.info("live state gen %d: days %s..%s, %d runs", self.generation, days[0], days[1],
                     len(gen.state.runs))
            return True

    def start_refresh(self, interval_s: float = DEFAULT_REFRESH_S) -> None:
        """Start the background refresh thread (idempotent)."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()

        def loop():
            while not self._stop.wait(interval_s):
                try:
                    self.refresh()
                except Exception:   # never kill the thread
                    log.exception("live refresh loop error")

        self._thread = threading.Thread(target=loop, name="tle-live-refresh", daemon=True)
        self._thread.start()

    def stop_refresh(self) -> None:
        self._stop.set()
        t, self._thread = self._thread, None
        if t is not None:
            t.join(timeout=5)

    # ================================================================ helpers
    @property
    def state(self) -> LakeState:
        return self._cur.state

    @property
    def days(self) -> tuple[date, date]:
        return self._cur.days

    def now(self) -> datetime:
        return to_utc(self.clock.now())

    def clamp(self, at: datetime) -> datetime:
        at, now = to_utc(at), self.now()
        return now if at > now + FUTURE_SLACK else at

    # ================================================================ ServeEngine
    def replay_info(self) -> ReplayInfo:
        g = self._cur
        return ReplayInfo(first_day=g.days[0], last_day=g.days[1], default_start=self.now(),
                          corridor=g.corridor(BZA_CORRIDOR))

    def corridor(self, stations: list[str]) -> list[CorridorStation]:
        return self._cur.corridor(stations)

    def corridor_runs(self, stations: list[str], at: datetime) -> list[RunSummary]:
        return self._cur.corridor_runs(stations, self.clamp(at))

    def find_run(self, train_no: str, service_date: date) -> str | None:
        return self._cur.find_run(train_no, service_date)

    def run_view(self, run_id: str, at: datetime) -> RunView:
        return self._cur.run_view(run_id, self.clamp(at))

    def stop_history(self, run_id: str, seq: int, at: datetime) -> list[StopForecast]:
        return self._cur.stop_history(run_id, seq, self.clamp(at))

    def station_board(self, station: str, at: datetime, window_min: int = 120) -> list[BoardRow]:
        return self._cur.station_board(station, self.clamp(at), window_min)

    def explain(self, fc_id: str) -> ExplainView:
        return self._cur.explain(fc_id)

    def hold(self, stations: list[str], at: datetime, run_id: str, station: str,
             minutes: float) -> list[HoldRow]:
        return self._cur.hold(stations, self.clamp(at), run_id, station, minutes)

    # ================================================================ extras
    def features_at(self, run_id: str, at: datetime):
        return self._cur.features_at(run_id, self.clamp(at))

    def flush_ledger(self):
        return self._base.flush_ledger()

    def replay_engine(self, source: str = "pjay_live", days: tuple[date, date] | None = None,
                      margin_days: int = 1):
        """A REPLAY LakeEngine over `source` (default: the dataset's test split days from the model
        card) that shares this engine's model, issuer, network graph and ledger instead of loading
        them a second time. Used by TLE_ENGINE=live+lake (one process, live at / and replay at
        /replay). The replay state uses the normal replay rule (no available_at)."""
        return replay_from(self._base, source=source, days=days, margin_days=margin_days,
                           log=self._log)


def replay_from(base, *, source: str = "pjay_live", days: tuple[date, date] | None = None,
                margin_days: int = 1, log=None):
    """Shallow copy of a loaded LakeEngine with its own LakeState / window / caches. Mirrors
    LakeEngine.__init__ for everything that depends on `source` and `days`."""
    if days is None:
        lo, hi = base.issuer.card["split_dates"]["test"]
        days = (date.fromisoformat(lo), date.fromisoformat(hi))
    load_days = (days[0] - timedelta(days=margin_days), days[1])
    eng = copy.copy(base)
    eng.source = source
    eng.days = (days[0], days[1])
    eng.state = LakeState(base.lake, source, load_days, log=log)
    eng.at_min = datetime(load_days[0].year, load_days[0].month, load_days[0].day, tzinfo=UTC) - timedelta(hours=6)
    eng.at_max = datetime(days[1].year, days[1].month, days[1].day, tzinfo=UTC) + timedelta(days=3)
    _fresh_caches(eng)
    return eng


def _fresh_caches(eng) -> None:
    """Replace every private dict/LRU attribute of a shallow copy (shared objects stay shared)."""
    for k, v in list(vars(eng).items()):
        if not k.startswith("_"):
            continue
        if isinstance(v, OrderedDict) and hasattr(v, "n"):
            setattr(eng, k, type(v)(v.n))
        elif type(v) is dict:
            setattr(eng, k, {})


__all__ = ["LiveEngine", "ist_days", "replay_from", "FUTURE_SLACK", "DEFAULT_REFRESH_S"]
