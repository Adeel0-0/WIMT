"""C35: the live collector. Keeps the lake filled with RailRadar data without overspending.

    tick(now)
      board sweep   every budget.board_interval_min (grid aligned to IST midnight), active hours
                    only: station_live(hub) for each config.hubs -> parse_station -> write_batch
      exceptions    at most every config.exceptions_every_min, active hours only
    fetch_train()   on demand (API / rider opens a train), TTL-cached, detail sub-cap

Every call goes through `budget.allow` first and `budget.record` after (failures included).
A failing call or parser never raises out of tick(); it is counted and logged. Log lines and
health() never contain the API key (messages are scrubbed of $RAILRADAR_API_KEY as well).
"""
from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from tle.core.clock import WallClock
from tle.core.ids import normalise_train_no, run_id as make_run_id
from tle.ingest.base import EventBatch
from tle.lake.writer import write_batch
from tle.live.budget import board_slot, in_active_hours
from tle.live.contract import ENV_KEY, SOURCE, Budget, LiveConfig, RailRadarClient, RRResponse

POLL_S = 20.0           # run_forever wake-up interval

_logger = logging.getLogger("tle.live.collector")


def _default_log(msg: str) -> None:
    _logger.info(msg)


def _lazy(name: str) -> Callable | None:
    """tle.ingest.railradar.<name>, imported on first use (module built by card C34)."""
    try:
        import importlib
        return getattr(importlib.import_module("tle.ingest.railradar"), name, None)
    except ImportError:
        return None


class Collector:
    def __init__(self, client: RailRadarClient | None, budget: Budget, lake: Path,
                 config: LiveConfig, *, parse_train: Callable | None = None,
                 parse_station: Callable | None = None, parse_exceptions: Callable | None = None,
                 clock=None, log: Callable[[str], None] | None = None,
                 secrets: tuple[str, ...] = ()):
        self.client = client
        self.budget = budget
        self.lake = Path(lake)
        self.config = config
        self._parse_train = parse_train
        self._parse_station = parse_station
        self._parse_exceptions = parse_exceptions
        self.clock = clock or WallClock()
        self._log = log or _default_log
        self._secrets = tuple(s for s in secrets if s)
        self._write_lock = threading.Lock()     # write_batch merges are read-modify-write
        self._sweep_lock = threading.Lock()     # one board/exceptions sweep at a time
        self._detail_lock = threading.Lock()    # detail fetches + TTL cache (not blocked by sweeps)
        self._cache: dict[tuple[str, str | None], tuple[datetime, dict]] = {}
        self.last_success: dict[str, str | None] = {h: None for h in config.hubs}
        self.last_board_slot: tuple[str, int] | None = None
        self.last_exceptions_at: datetime | None = None
        self.last_tick_at: datetime | None = None
        self.last_error: str | None = None
        self.calls = 0
        self.errors = 0
        self.rows_written = 0

    # ---- plumbing ---------------------------------------------------------------------------
    def _scrub(self, text: str) -> str:
        for s in (*self._secrets, os.environ.get(ENV_KEY, "")):
            if s:
                text = text.replace(s, "***")
        return text

    def log(self, msg: str) -> None:
        self._log(self._scrub(msg))

    def _error(self, what: str, detail: str) -> None:
        self.errors += 1
        self.last_error = self._scrub(f"{what}: {detail}")[:300]
        self.log(f"collector error {self.last_error}")

    def _parser(self, which: str) -> Callable | None:
        attr = {"train": "_parse_train", "station": "_parse_station",
                "exceptions": "_parse_exceptions"}[which]
        fn = getattr(self, attr)
        if fn is None:
            fn = _lazy({"train": "parse_train_live", "station": "parse_station_live",
                        "exceptions": "parse_exceptions"}[which])
            setattr(self, attr, fn)
        return fn

    def _call(self, endpoint: str, key: str, fn: Callable[[], RRResponse]) -> RRResponse:
        """Run one client call; always returns an RRResponse and always records it."""
        try:
            resp = fn()
        except Exception as e:  # noqa: BLE001 - transport bugs must not kill the loop
            resp = RRResponse(endpoint=endpoint, key=key, status=0, payload=None,
                              fetched_at=self.clock.now().astimezone(UTC),
                              error_code=type(e).__name__)
            self._error(f"{endpoint}({key})", f"{type(e).__name__}: {e}")
        self.calls += 1
        try:
            self.budget.record(resp)
        except Exception as e:  # noqa: BLE001
            self._error("budget.record", f"{type(e).__name__}: {e}")
        return resp

    @staticmethod
    def _ok(resp: RRResponse) -> bool:
        return (200 <= resp.status < 300 and isinstance(resp.payload, dict)
                and resp.payload.get("success", True) is not False)

    def _write(self, batch: EventBatch, what: str) -> int:
        if batch is None:
            return 0
        if batch.source != SOURCE:
            self.log(f"warning: {what} batch source {batch.source!r} != {SOURCE!r}")
        from tle.live.align import align_batch  # NTES stop numbering (integrator, C39)

        with self._write_lock:
            batch, st = align_batch(batch, self.lake)
            if st["dropped_obs"] or st["no_schedule_runs"]:
                self.log(f"{what}: align dropped {st['dropped_obs']} obs, "
                         f"{st['no_schedule_runs']} runs without a schedule, borrowed {st['borrowed']}")
            write_batch(batch, self.lake)
        n = sum(batch.counts().values())
        self.rows_written += n
        return n

    # ---- board sweep ------------------------------------------------------------------------
    def _board_interval(self, now: datetime) -> float:
        fn = getattr(self.budget, "board_interval_min", None)
        try:
            return float(fn(now)) if callable(fn) else self.config.board_every_min
        except Exception:  # noqa: BLE001
            return self.config.board_every_min

    def board_due(self, now: datetime) -> bool:
        if not in_active_hours(now, self.config):
            return False
        return board_slot(now, self._board_interval(now)) != self.last_board_slot

    def sweep_boards(self, now: datetime | None = None) -> dict:
        now = now or self.clock.now()
        out = {"hubs": {}, "calls": 0, "rows": 0, "skipped": None}
        if not in_active_hours(now, self.config):
            out["skipped"] = "inactive"
            return out
        if self.client is None:
            out["skipped"] = "no_key"
            return out
        with self._sweep_lock:
            self.last_board_slot = board_slot(now, self._board_interval(now))
            for hub in self.config.hubs:
                if not self.budget.allow("board", now):
                    out["skipped"] = "budget"
                    out["hubs"][hub] = "budget"
                    continue
                resp = self._call("station_live", hub,
                                  lambda h=hub: self.client.station_live(h, hours=self.config.board_hours))
                out["calls"] += 1
                if not self._ok(resp):
                    if resp.status != 0:
                        self._error(f"station_live({hub})",
                                    f"HTTP {resp.status} {resp.error_code or ''}".strip())
                    out["hubs"][hub] = f"error:{resp.status}"
                    continue
                try:
                    parse = self._parser("station")
                    if parse is None:
                        raise RuntimeError("tle.ingest.railradar.parse_station_live unavailable")
                    n = self._write(parse(resp.payload, fetched_at=resp.fetched_at), f"board {hub}")
                except Exception as e:  # noqa: BLE001
                    self._error(f"parse/write board {hub}", f"{type(e).__name__}: {e}")
                    out["hubs"][hub] = "error:parse"
                    continue
                self.last_success[hub] = resp.fetched_at.astimezone(UTC).isoformat()
                out["hubs"][hub] = n
                out["rows"] += n
        self.log(f"board sweep calls={out['calls']} rows={out['rows']} hubs={out['hubs']}")
        return out

    # ---- exceptions -------------------------------------------------------------------------
    def exceptions_due(self, now: datetime) -> bool:
        interval = self.config.exceptions_every_min
        if interval <= 0 or not in_active_hours(now, self.config):
            return False
        last = self.last_exceptions_at
        return last is None or now - last >= timedelta(minutes=interval)

    def sweep_exceptions(self, now: datetime | None = None) -> dict:
        now = now or self.clock.now()
        out = {"called": False, "rows": 0, "skipped": None}
        if self.client is None:
            out["skipped"] = "no_key"
            return out
        interval = self.config.exceptions_every_min
        if interval <= 0:
            out["skipped"] = "disabled"
            return out
        if self.last_exceptions_at and now - self.last_exceptions_at < timedelta(minutes=interval):
            out["skipped"] = "not_due"
            return out
        if not self.budget.allow("exceptions", now):
            out["skipped"] = "budget"
            return out
        with self._sweep_lock:
            self.last_exceptions_at = now
            resp = self._call("exceptions", "", lambda: self.client.exceptions())
            out["called"] = True
            if not self._ok(resp):
                if resp.status != 0:
                    self._error("exceptions", f"HTTP {resp.status} {resp.error_code or ''}".strip())
                return out
            parse = self._parser("exceptions")
            if parse is None:          # no adapter for this endpoint yet: call kept for health only
                return out
            try:
                out["rows"] = self._write(parse(resp.payload, fetched_at=resp.fetched_at), "exceptions")
            except Exception as e:  # noqa: BLE001
                self._error("parse/write exceptions", f"{type(e).__name__}: {e}")
        return out

    # ---- on-demand detail -------------------------------------------------------------------
    def fetch_train(self, train_no: str, start_date: date | None = None,
                    now: datetime | None = None) -> dict:
        """-> {"run_id", "fetched", "reason"}; reason per contract (ok|cached|budget|no_key|...)."""
        now = now or self.clock.now()
        tn = normalise_train_no(train_no)
        key = (tn, start_date.isoformat() if start_date else None)
        with self._detail_lock:
            hit = self._cache.get(key)
            if hit and (now - hit[0]).total_seconds() < self.config.detail_ttl_s:
                return {"run_id": hit[1]["run_id"], "fetched": False, "reason": "cached"}
            if self.client is None:
                return {"run_id": None, "fetched": False, "reason": "no_key"}
            if not self.budget.allow("detail", now):
                return {"run_id": hit[1]["run_id"] if hit else None, "fetched": False,
                        "reason": "budget"}
            resp = self._call("train_live", tn, lambda: self.client.train_live(tn, start_date))
            if resp.status == 404 or (resp.error_code or "").upper() in ("NOT_FOUND", "TRAIN_NOT_FOUND"):
                res = {"run_id": None, "fetched": True, "reason": "not_found"}
                self._cache[key] = (now, res)
                return res
            if not self._ok(resp):
                if resp.status != 0:
                    self._error(f"train_live({tn})", f"HTTP {resp.status} {resp.error_code or ''}".strip())
                return {"run_id": None, "fetched": resp.status != 0, "reason": "error"}
            try:
                parse = self._parser("train")
                if parse is None:
                    raise RuntimeError("tle.ingest.railradar.parse_train_live unavailable")
                batch = parse(resp.payload, fetched_at=resp.fetched_at)
                rid = _batch_run_id(batch)
                if rid is None:
                    res = {"run_id": None, "fetched": True, "reason": "not_running"}
                else:
                    self._write(batch, f"train {tn}")
                    res = {"run_id": rid, "fetched": True, "reason": "ok"}
            except Exception as e:  # noqa: BLE001
                self._error(f"parse/write train {tn}", f"{type(e).__name__}: {e}")
                return {"run_id": make_run_id(tn, start_date) if start_date else None,
                        "fetched": True, "reason": "error"}
            self._cache[key] = (now, res)
            if start_date is None and res["run_id"]:
                # also serve explicit-date lookups for the same run from the cache
                self._cache[(tn, res["run_id"].split(":", 1)[1])] = (now, res)
            self._prune(now)
            return res

    def _prune(self, now: datetime) -> None:
        ttl = self.config.detail_ttl_s
        for k in [k for k, (t, _) in self._cache.items() if (now - t).total_seconds() >= ttl]:
            del self._cache[k]

    # ---- loop -------------------------------------------------------------------------------
    def tick(self, now: datetime | None = None) -> dict:
        """Do whatever is due. Never raises."""
        now = now or self.clock.now()
        self.last_tick_at = now
        out: dict = {"boards": None, "exceptions": None}
        try:
            if self.board_due(now):
                out["boards"] = self.sweep_boards(now)
        except Exception as e:  # noqa: BLE001
            self._error("tick/boards", f"{type(e).__name__}: {e}")
        try:
            if self.exceptions_due(now):
                out["exceptions"] = self.sweep_exceptions(now)
        except Exception as e:  # noqa: BLE001
            self._error("tick/exceptions", f"{type(e).__name__}: {e}")
        return out

    def run_forever(self, stop_event: threading.Event, poll_s: float = POLL_S) -> None:
        self.log(f"collector start hubs={','.join(self.config.hubs)} lake={self.lake}")
        while not stop_event.is_set():
            self.tick()
            stop_event.wait(poll_s)
        self.log("collector stopped")

    def health(self, now: datetime | None = None) -> dict:
        now = now or self.clock.now()
        try:
            budget = self.budget.status(now)
        except Exception as e:  # noqa: BLE001
            budget = {"error": self._scrub(f"{type(e).__name__}: {e}")}
        return {
            "source": SOURCE,
            "key_configured": self.client is not None,
            "hubs": dict(self.last_success),
            "calls": self.calls,
            "errors": self.errors,
            "last_error": self.last_error,
            "rows_written": self.rows_written,
            "last_tick_at": self.last_tick_at.astimezone(UTC).isoformat() if self.last_tick_at else None,
            "active_now": in_active_hours(now, self.config),
            "cache_entries": len(self._cache),
            "budget": budget,
        }


def _batch_run_id(batch: EventBatch) -> str | None:
    for table in ("schedule_rev", "observation", "exception"):
        df = batch.get(table)
        if df.height and "run_id" in df.columns:
            vals = df["run_id"].drop_nulls()
            if vals.len():
                return str(vals[0])
    return None


__all__ = ["Collector"]
