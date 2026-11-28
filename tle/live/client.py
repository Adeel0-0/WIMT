"""HTTP client for the RailRadar API (implements tle.live.contract.RailRadarClient).

* Auth: ``X-Api-Key`` header, key from the constructor or env ``RAILRADAR_API_KEY``.
  The key is never logged, never written to disk and redacted from every error text.
* Retries: network errors and 5xx only (max 3 attempts, exponential backoff + jitter).
  4xx is never retried, 429 included, so the budget can react. 500 ``DB_SCHEMA_ERROR``
  is not retried either (RailRadar docs: retrying won't fix it).
* Quota: ``X-RateLimit-{Limit,Remaining}-{Month,Min}`` -> ``RRResponse.quota``.
* Raw bodies: every JSON body is saved to ``raw_dir/<IST date>/<endpoint>_<key>_<epoch_ms>.json``
  (private, gitignored ``data/``). ``raw_dir=None`` disables saving.
* Tests inject ``session=httpx.Client(transport=httpx.MockTransport(...))`` and ``sleep``.
"""
from __future__ import annotations

import json
import logging
import os
import random
import re
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import httpx

from tle.live.contract import BASE_URL, ENV_KEY, RAW_DIR, RRResponse

log = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
MAX_ATTEMPTS = 3
BOARD_HOURS = (2, 4, 6, 8)
_QUOTA_HEADERS = {
    "limit_month": "X-RateLimit-Limit-Month",
    "remaining_month": "X-RateLimit-Remaining-Month",
    "limit_min": "X-RateLimit-Limit-Min",
    "remaining_min": "X-RateLimit-Remaining-Min",
}
_NO_RETRY_5XX = {"DB_SCHEMA_ERROR"}
_REDACTED = "***"

__all__ = ["HttpRailRadarClient", "parse_quota", "MAX_ATTEMPTS"]


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_quota(headers: httpx.Headers | dict) -> dict[str, int]:
    """X-RateLimit-* headers -> {"limit_month", "remaining_month", "limit_min", "remaining_min"}."""
    h = headers if isinstance(headers, httpx.Headers) else httpx.Headers(headers)
    out: dict[str, int] = {}
    for k, name in _QUOTA_HEADERS.items():
        v = h.get(name)
        if v is None:
            continue
        try:
            out[k] = int(float(v.strip()))
        except ValueError:
            continue
    return out


def _error_code(payload: dict | None) -> str | None:
    if isinstance(payload, dict) and payload.get("success") is False:
        err = payload.get("error")
        if isinstance(err, dict) and err.get("code") is not None:
            return str(err["code"])
        return "UNKNOWN_ERROR"
    return None


def _safe_name(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "-", s) or "all"


class HttpRailRadarClient:
    """Synchronous RailRadar client. Thread-safe as long as the httpx session is."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str = BASE_URL,
        timeout: float = 15,
        session: httpx.Client | None = None,
        raw_dir: str | os.PathLike | None = RAW_DIR,
        clock: Callable[[], datetime] = _utcnow,
        sleep: Callable[[float], None] = time.sleep,
        backoff_s: float = 0.5,
    ) -> None:
        key = api_key if api_key is not None else os.environ.get(ENV_KEY)
        self.__key = (key or "").strip() or None
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._session = session or httpx.Client(timeout=timeout)
        self.raw_dir = Path(raw_dir) if raw_dir is not None else None
        self._clock = clock
        self._sleep = sleep
        self._backoff = backoff_s

    # never show the key
    def __repr__(self) -> str:
        return f"HttpRailRadarClient(base_url={self.base_url!r}, key_configured={self.key_configured})"

    @property
    def key_configured(self) -> bool:
        return self.__key is not None

    def close(self) -> None:
        self._session.close()

    # ------------------------------------------------------------------ protocol
    def train_live(self, number: str, start_date: date | None = None) -> RRResponse:
        number = str(number).strip()
        params = {"date": start_date.isoformat()} if start_date is not None else {}
        return self._get("train_live", number, f"/v1/trains/{quote(number, safe='')}/live", params)

    def station_live(self, code: str, hours: int = 4) -> RRResponse:
        if hours not in BOARD_HOURS:
            raise ValueError(f"hours must be one of {BOARD_HOURS}, got {hours!r}")
        code = str(code).strip().upper()
        return self._get("station_live", code, f"/v1/stations/{quote(code, safe='')}/live",
                         {"hours": str(hours)})

    def exceptions(self) -> RRResponse:
        return self._get("exceptions", "", "/v1/trains/exceptions", {})

    # ------------------------------------------------------------------ internals
    def _redact(self, text: str) -> str:
        return text.replace(self.__key, _REDACTED) if self.__key else text

    def _get(self, endpoint: str, key: str, path: str, params: dict) -> RRResponse:
        if self.__key is None:
            log.warning("railradar %s %s: no API key configured (%s)", endpoint, key, ENV_KEY)
            return RRResponse(endpoint=endpoint, key=key, status=0, payload=None,
                              fetched_at=self._clock(), error_code="NO_KEY")
        url = self.base_url + path
        headers = {"X-Api-Key": self.__key, "Accept": "application/json"}
        last_err = "unknown"
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                r = self._session.get(url, params=params, headers=headers, timeout=self.timeout)
            except httpx.HTTPError as e:
                last_err = self._redact(f"{type(e).__name__}: {e}")
                log.warning("railradar %s %s: network error (attempt %d/%d): %s",
                            endpoint, key, attempt, MAX_ATTEMPTS, last_err)
                if attempt < MAX_ATTEMPTS:
                    self._pause(attempt)
                    continue
                return RRResponse(endpoint=endpoint, key=key, status=0, payload=None,
                                  fetched_at=self._clock(), error_code="NETWORK_ERROR")
            fetched = self._clock()
            payload = self._json(r)
            code = _error_code(payload)
            if r.status_code >= 500 and code not in _NO_RETRY_5XX and attempt < MAX_ATTEMPTS:
                log.warning("railradar %s %s: HTTP %d %s (attempt %d/%d), retrying",
                            endpoint, key, r.status_code, code, attempt, MAX_ATTEMPTS)
                self._save(endpoint, key, r, fetched)
                self._pause(attempt)
                continue
            self._save(endpoint, key, r, fetched)
            if code is None and r.status_code >= 400:
                code = f"HTTP_{r.status_code}"
            elif code is None and payload is None:
                code = "INVALID_JSON"
            log.info("railradar %s %s: HTTP %d%s", endpoint, key, r.status_code,
                     f" {code}" if code else "")
            return RRResponse(endpoint=endpoint, key=key, status=r.status_code, payload=payload,
                              fetched_at=fetched, quota=parse_quota(r.headers), error_code=code)
        raise AssertionError("unreachable")  # pragma: no cover

    def _pause(self, attempt: int) -> None:
        base = self._backoff * (2 ** (attempt - 1))
        self._sleep(base + random.uniform(0, base / 2))

    @staticmethod
    def _json(r: httpx.Response) -> dict | None:
        try:
            v = r.json()
        except (ValueError, UnicodeDecodeError):
            return None
        return v if isinstance(v, dict) else None

    def _save(self, endpoint: str, key: str, r: httpx.Response, fetched: datetime) -> None:
        if self.raw_dir is None or self._json(r) is None:
            return
        day = fetched.astimezone(IST).date().isoformat()
        ms = int(fetched.timestamp() * 1000)
        d = self.raw_dir / day
        try:
            d.mkdir(parents=True, exist_ok=True)
            p = d / f"{endpoint}_{_safe_name(key)}_{ms}.json"
            body = self._redact(r.text)
            # keep one file per call even if two calls land in the same ms
            n = 1
            while p.exists():
                p = d / f"{endpoint}_{_safe_name(key)}_{ms}_{n}.json"
                n += 1
            p.write_text(body, encoding="utf-8")
        except OSError as e:
            log.warning("railradar: could not save raw body: %s", self._redact(str(e)))


if __name__ == "__main__":  # pragma: no cover - manual smoke test once a key exists
    import sys

    c = HttpRailRadarClient()
    resp = c.train_live(sys.argv[1] if len(sys.argv) > 1 else "12728")
    print(resp.status, resp.error_code, resp.quota, json.dumps(resp.payload)[:300] if resp.payload else None)
