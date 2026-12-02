"""Polite, disk-cached FMP HTTP client for historical research and live scoring."""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
from dotenv import load_dotenv

from .config import BACKEND_DIR

_ENV_LOADED = False
_ENV_LOCK = threading.Lock()


def _ensure_env() -> str:
    global _ENV_LOADED
    with _ENV_LOCK:
        if not _ENV_LOADED:
            env_path = BACKEND_DIR / ".env"
            if env_path.exists():
                load_dotenv(env_path, override=False)
            _ENV_LOADED = True
    key = os.getenv("FMP_API_KEY")
    if not key:
        raise RuntimeError("FMP_API_KEY is not set in environment or backend/.env")
    return key


class RateLimiter:
    """Simple thread-safe token bucket to keep FMP API calls polite."""

    def __init__(self, calls_per_second: float = 5.0):
        self.min_interval = 1.0 / max(calls_per_second, 0.1)
        self._lock = threading.Lock()
        self._last_call = 0.0

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            delta = now - self._last_call
            if delta < self.min_interval:
                time.sleep(self.min_interval - delta)
            self._last_call = time.monotonic()


class FMPClient:
    """Thread-safe FMP v3/stable client with retry/backoff and optional disk cache."""

    V3_BASE = "https://financialmodelingprep.com/api/v3"
    STABLE_BASE = "https://financialmodelingprep.com/stable"

    def __init__(self, calls_per_second: float = 3.5, timeout: int = 30):
        self.api_key = _ensure_env()
        self.limiter = RateLimiter(calls_per_second=calls_per_second)
        self.timeout = timeout
        self._local = threading.local()

    def _session(self) -> requests.Session:
        sess = getattr(self._local, "session", None)
        if sess is None:
            sess = requests.Session()
            sess.headers.update({"User-Agent": "Finch-Research/1.0"})
            self._local.session = sess
        return sess

    def get(
        self,
        endpoint: str,
        params: Optional[Dict[str, Any]] = None,
        *,
        stable: bool = False,
        cache_path: Optional[Path] = None,
        max_retries: int = 6,
    ) -> Any:
        if cache_path is not None and cache_path.exists():
            with cache_path.open("r", encoding="utf-8") as f:
                return json.load(f)

        base = self.STABLE_BASE if stable else self.V3_BASE
        url = f"{base}{endpoint}"
        req_params = dict(params or {})
        req_params["apikey"] = self.api_key

        last_err: Optional[Exception] = None
        for attempt in range(max_retries):
            self.limiter.wait()
            try:
                resp = self._session().get(url, params=req_params, timeout=self.timeout)
                if resp.status_code == 429:
                    backoff = min(5.0 * (attempt + 1), 30.0)
                    time.sleep(backoff)
                    last_err = RuntimeError(f"HTTP 429 for {endpoint}")
                    continue
                if resp.status_code >= 500:
                    backoff = min(2.0 ** attempt, 12.0)
                    time.sleep(backoff)
                    last_err = RuntimeError(f"HTTP {resp.status_code} for {endpoint}")
                    continue
                resp.raise_for_status()
                data = resp.json()
                if isinstance(data, dict) and data.get("Error Message"):
                    raise RuntimeError(f"FMP error for {endpoint}: {data['Error Message']}")
                if cache_path is not None:
                    cache_path.parent.mkdir(parents=True, exist_ok=True)
                    tmp = cache_path.with_suffix(cache_path.suffix + ".tmp")
                    with tmp.open("w", encoding="utf-8") as f:
                        json.dump(data, f)
                    tmp.replace(cache_path)
                return data
            except Exception as e:
                last_err = e
                time.sleep(min(1.5 * (attempt + 1), 6.0))

        raise RuntimeError(f"FMP request failed after {max_retries} attempts for {endpoint}: {last_err}")

    def earning_calendar(self, frm: str, to: str, cache_path: Optional[Path] = None) -> List[Dict[str, Any]]:
        data = self.get("/earning_calendar", {"from": frm, "to": to}, cache_path=cache_path)
        return data if isinstance(data, list) else []

    def historical_prices(
        self,
        symbol: str,
        frm: str,
        to: str,
        cache_path: Optional[Path] = None,
    ) -> List[Dict[str, Any]]:
        """Fetch full multi-year daily OHLCV for a single symbol.

        Note: FMP's multi-symbol batch endpoint silently truncates to ~251 trading days;
        single-symbol requests return the full requested date range.
        """
        data = self.get(
            f"/historical-price-full/{symbol}",
            {"from": frm, "to": to},
            cache_path=cache_path,
        )
        if isinstance(data, dict) and isinstance(data.get("historical"), list):
            return data["historical"]
        return []

    def historical_prices_batch(
        self,
        symbols: List[str],
        frm: str,
        to: str,
    ) -> Dict[str, List[Dict[str, Any]]]:
        """Fetch daily OHLCV for up to 5 symbols in a single call (truncated to ~1yr by FMP)."""
        if not symbols:
            return {}
        joined = ",".join(symbols[:5])
        data = self.get(f"/historical-price-full/{joined}", {"from": frm, "to": to})
        out: Dict[str, List[Dict[str, Any]]] = {}
        if isinstance(data, dict):
            if "historicalStockList" in data:
                for entry in data.get("historicalStockList", []):
                    sym = entry.get("symbol")
                    hist = entry.get("historical")
                    if sym and isinstance(hist, list):
                        out[sym] = hist
            elif "symbol" in data and isinstance(data.get("historical"), list):
                out[data["symbol"]] = data["historical"]
        return out

    def quotes(self, symbols: List[str]) -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        uniq = sorted({s.upper() for s in symbols})
        for i in range(0, len(uniq), 100):
            batch = uniq[i : i + 100]
            data = self.get("/quote/" + ",".join(batch))
            if isinstance(data, dict) and data.get("symbol"):
                data = [data]
            if isinstance(data, list):
                for q in data:
                    if isinstance(q, dict) and q.get("symbol"):
                        out[q["symbol"]] = q
        return out
