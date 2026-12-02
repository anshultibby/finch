"""
Engine 1: The 60-Second Brokerage Trade Autopsy & Personal Mistake Guard.

Turns a user's raw brokerage execution history (Robinhood filled orders or
SnapTrade synced `Transaction` rows) into:
  1. FIFO-reconstructed closed round-trips (realized P&L, return %, holding days,
     MFE, MAE) and marked-to-market open lots.
  2. Market-context enrichment using real historical daily OHLCV (FMP primary
     with Polygon fallback, backed by in-memory + persistent disk cache):
     entry-day gap/intraday move, entry vs prior close, RVOL vs 20d avg,
     5d pre-entry run-up, exact-window SPY benchmark alpha (% and $),
     post-exit +5d/+20d drift, sizing vs median, and post-loss tilt detection.
  3. Quantified Behavioral Leak Detector & Personal Edge Profile across six
     concrete behavioral axes with exact $ cost, win rate, SPY alpha, bootstrap
     95% CIs, t-test p-values, and small-sample confidence notes.
  4. Pre-Trade Mistake Guard (`evaluate_planned_trade`) that scores any proposed
     order against *this specific user's* historical losing patterns and edge.
"""
from __future__ import annotations

import asyncio
import bisect
import json
import logging
import math
import os
import tempfile
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import httpx
import numpy as np
from scipy import stats as scipy_stats

logger = logging.getLogger(__name__)

# ── Threshold constants ──────────────────────────────────────────────────────

CHASE_DAY_PCT_THRESHOLD = 4.0
CHASE_5D_PCT_THRESHOLD = 10.0
HIGH_RVOL_THRESHOLD = 2.0
TILT_TRADING_DAYS_WINDOW = 3
OVERSIZE_MEDIAN_MULTIPLIER = 1.5
PANIC_REBOUND_5D_PCT = 5.0
PANIC_REBOUND_20D_PCT = 10.0
EARLY_CUT_20D_PCT = 8.0
GOOD_STOP_20D_PCT = -3.0

DEFAULT_BENCHMARK = "SPY"
DEFAULT_CACHE_DIR = os.getenv(
    "TRADE_AUTOPSY_CACHE_DIR",
    os.path.join(tempfile.gettempdir(), "finch_trade_autopsy_ohlcv_cache"),
)

# In-memory cache: key -> (fetched_epoch, bars_asc)
_MEM_OHLCV_CACHE: Dict[str, Tuple[float, List[Dict[str, Any]]]] = {}
_MEM_CACHE_TTL_SECONDS = 6 * 3600  # 6 hours for historical EOD bars
_DISK_CACHE_TTL_SECONDS = 24 * 3600  # 24 hours on disk


# ── Small numeric & date utilities ───────────────────────────────────────────

def _safe_float(v: Any, default: float = 0.0) -> float:
    try:
        if v is None:
            return default
        f = float(v)
        return f if math.isfinite(f) else default
    except (TypeError, ValueError):
        return default


def _round_opt(v: Optional[float], digits: int = 2) -> Optional[float]:
    if v is None:
        return None
    try:
        f = float(v)
        return round(f, digits) if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def _parse_timestamp(raw: Any) -> Optional[datetime]:
    """Parse ISO string / datetime / date into timezone-aware UTC datetime."""
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.astimezone(timezone.utc) if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    if isinstance(raw, date):
        return datetime(raw.year, raw.month, raw.day, tzinfo=timezone.utc)
    s = str(raw).strip()
    if not s:
        return None
    # Handle trailing 'Z'
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y/%m/%d"):
        try:
            dt = datetime.strptime(s[:19], fmt)
            return dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _iso_date(dt: datetime) -> str:
    return dt.date().isoformat()


def _sanitize_symbol(symbol: str) -> str:
    return (symbol or "").strip().upper()


def _load_env_if_needed() -> None:
    """Ensure FMP_API_KEY / POLYGON_API_KEY are loaded if running outside FastAPI."""
    if os.getenv("FMP_API_KEY") or os.getenv("POLYGON_API_KEY"):
        return
    try:
        from dotenv import load_dotenv
        candidate = Path(__file__).resolve().parents[1] / ".env"
        if candidate.exists():
            load_dotenv(candidate, override=False)
    except Exception:
        pass


# ── Market Data Store (FMP primary + Polygon fallback + Mem/Disk Cache) ──────

@dataclass
class OHLCVSeries:
    """Sorted ascending daily OHLCV bars for one symbol with O(log N) lookup."""
    symbol: str
    dates: List[str]
    opens: List[float]
    highs: List[float]
    lows: List[float]
    closes: List[float]
    volumes: List[float]

    @classmethod
    def from_bars(cls, symbol: str, bars: List[Dict[str, Any]]) -> "OHLCVSeries":
        # Deduplicate by date and sort ascending
        by_date: Dict[str, Dict[str, Any]] = {}
        for b in bars:
            d = str(b.get("date") or "")[:10]
            if not d:
                continue
            c = _safe_float(b.get("close"))
            if c <= 0:
                continue
            by_date[d] = {
                "date": d,
                "open": _safe_float(b.get("open"), c),
                "high": _safe_float(b.get("high"), c),
                "low": _safe_float(b.get("low"), c),
                "close": c,
                "volume": max(0.0, _safe_float(b.get("volume"), 0.0)),
            }
        ordered = [by_date[d] for d in sorted(by_date.keys())]
        return cls(
            symbol=symbol.upper(),
            dates=[x["date"] for x in ordered],
            opens=[x["open"] for x in ordered],
            highs=[x["high"] for x in ordered],
            lows=[x["low"] for x in ordered],
            closes=[x["close"] for x in ordered],
            volumes=[x["volume"] for x in ordered],
        )

    def __len__(self) -> int:
        return len(self.dates)

    def index_on_or_before(self, target_date: str) -> Optional[int]:
        """Exact trading day index, or nearest prior trading day (handles weekends/holidays)."""
        if not self.dates:
            return None
        idx = bisect.bisect_right(self.dates, target_date) - 1
        if idx < 0:
            return None
        return idx

    def index_on_or_after(self, target_date: str) -> Optional[int]:
        if not self.dates:
            return None
        idx = bisect.bisect_left(self.dates, target_date)
        if idx >= len(self.dates):
            return None
        return idx

    def trading_days_between(self, d1: str, d2: str) -> Optional[int]:
        """Number of trading sessions elapsed from d1 to d2 (>= 0)."""
        i1 = self.index_on_or_before(d1)
        i2 = self.index_on_or_before(d2)
        if i1 is None or i2 is None:
            return None
        return max(0, i2 - i1)

    def latest_close(self, as_of_date: Optional[str] = None) -> Tuple[Optional[str], Optional[float]]:
        if not self.dates:
            return None, None
        idx = self.index_on_or_before(as_of_date) if as_of_date else len(self.dates) - 1
        if idx is None:
            return None, None
        return self.dates[idx], self.closes[idx]


class MarketDataStore:
    """Async historical daily OHLCV fetcher with in-memory + disk cache.

    Supports FMP stable API -> FMP v3 API -> Polygon aggregates fallback,
    or an injected `price_provider` callable for deterministic offline tests.
    """

    def __init__(
        self,
        cache_dir: Optional[str] = DEFAULT_CACHE_DIR,
        concurrency: int = 8,
        price_provider: Optional[Callable[[str, str, str], List[Dict[str, Any]]]] = None,
    ):
        _load_env_if_needed()
        self.cache_dir = Path(cache_dir) if cache_dir else None
        if self.cache_dir is not None:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.concurrency = max(1, concurrency)
        self.price_provider = price_provider
        self.fmp_key = os.getenv("FMP_API_KEY") or ""
        self.polygon_key = os.getenv("POLYGON_API_KEY") or ""
        self.stats: Dict[str, Any] = {
            "symbols_requested": 0,
            "symbols_loaded": 0,
            "mem_cache_hits": 0,
            "disk_cache_hits": 0,
            "api_fetches": 0,
            "polygon_fallbacks": 0,
            "failed_symbols": [],
            "elapsed_ms": 0.0,
        }

    def _cache_key(self, symbol: str, start_date: str, end_date: str) -> str:
        return f"{symbol.upper()}_{start_date}_{end_date}"

    def _disk_path(self, symbol: str, start_date: str, end_date: str) -> Optional[Path]:
        if self.cache_dir is None:
            return None
        safe_sym = symbol.upper().replace("/", "_").replace("^", "_")
        return self.cache_dir / f"{safe_sym}_{start_date}_{end_date}.json"

    def _read_cache(self, symbol: str, start_date: str, end_date: str) -> Optional[List[Dict[str, Any]]]:
        key = self._cache_key(symbol, start_date, end_date)
        now = time.time()

        # 1. In-memory cache (also checks superset ranges cached for same symbol)
        mem = _MEM_OHLCV_CACHE.get(key)
        if mem and (now - mem[0]) < _MEM_CACHE_TTL_SECONDS:
            self.stats["mem_cache_hits"] += 1
            return mem[1]

        # 2. Disk cache
        p = self._disk_path(symbol, start_date, end_date)
        if p and p.exists():
            try:
                age = now - p.stat().st_mtime
                if age < _DISK_CACHE_TTL_SECONDS:
                    bars = json.loads(p.read_text(encoding="utf-8"))
                    if isinstance(bars, list) and bars:
                        _MEM_OHLCV_CACHE[key] = (now, bars)
                        self.stats["disk_cache_hits"] += 1
                        return bars
            except Exception as e:
                logger.debug("trade_autopsy: disk cache read failed for %s: %s", symbol, e)
        return None

    def _write_cache(self, symbol: str, start_date: str, end_date: str, bars: List[Dict[str, Any]]) -> None:
        if not bars:
            return
        key = self._cache_key(symbol, start_date, end_date)
        _MEM_OHLCV_CACHE[key] = (time.time(), bars)
        p = self._disk_path(symbol, start_date, end_date)
        if p is not None:
            try:
                p.write_text(json.dumps(bars), encoding="utf-8")
            except Exception as e:
                logger.debug("trade_autopsy: disk cache write failed for %s: %s", symbol, e)

    async def _fetch_fmp_stable(
        self, client: httpx.AsyncClient, symbol: str, start_date: str, end_date: str
    ) -> List[Dict[str, Any]]:
        if not self.fmp_key:
            return []
        url = "https://financialmodelingprep.com/stable/historical-price-eod/full"
        resp = await client.get(
            url,
            params={"symbol": symbol, "from": start_date, "to": end_date, "apikey": self.fmp_key},
        )
        if resp.status_code != 200:
            return []
        data = resp.json()
        if isinstance(data, list) and data and isinstance(data[0], dict) and "date" in data[0]:
            return data
        return []

    async def _fetch_fmp_v3(
        self, client: httpx.AsyncClient, symbol: str, start_date: str, end_date: str
    ) -> List[Dict[str, Any]]:
        if not self.fmp_key:
            return []
        url = f"https://financialmodelingprep.com/api/v3/historical-price-full/{symbol}"
        resp = await client.get(
            url,
            params={"from": start_date, "to": end_date, "apikey": self.fmp_key},
        )
        if resp.status_code != 200:
            return []
        data = resp.json()
        if isinstance(data, dict) and isinstance(data.get("historical"), list):
            return data["historical"]
        return []

    async def _fetch_polygon(
        self, client: httpx.AsyncClient, symbol: str, start_date: str, end_date: str
    ) -> List[Dict[str, Any]]:
        if not self.polygon_key:
            return []
        url = f"https://api.polygon.io/v2/aggs/ticker/{symbol}/range/1/day/{start_date}/{end_date}"
        resp = await client.get(
            url,
            params={"adjusted": "true", "sort": "asc", "limit": 50000, "apiKey": self.polygon_key},
        )
        if resp.status_code != 200:
            return []
        data = resp.json()
        results = data.get("results") if isinstance(data, dict) else None
        if not isinstance(results, list):
            return []
        bars: List[Dict[str, Any]] = []
        for r in results:
            ts_ms = r.get("t")
            if ts_ms is None:
                continue
            d_str = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc).date().isoformat()
            bars.append({
                "date": d_str,
                "open": r.get("o"),
                "high": r.get("h"),
                "low": r.get("l"),
                "close": r.get("c"),
                "volume": r.get("v", 0),
            })
        return bars

    async def _fetch_symbol(
        self,
        sem: asyncio.Semaphore,
        client: httpx.AsyncClient,
        symbol: str,
        start_date: str,
        end_date: str,
    ) -> Tuple[str, Optional[OHLCVSeries]]:
        sym = _sanitize_symbol(symbol)
        if self.price_provider is not None:
            bars = self.price_provider(sym, start_date, end_date)
            if bars:
                return sym, OHLCVSeries.from_bars(sym, bars)
            return sym, None

        cached = self._read_cache(sym, start_date, end_date)
        if cached is not None:
            return sym, OHLCVSeries.from_bars(sym, cached)

        async with sem:
            self.stats["api_fetches"] += 1
            bars: List[Dict[str, Any]] = []
            try:
                bars = await self._fetch_fmp_stable(client, sym, start_date, end_date)
            except Exception as e:
                logger.debug("trade_autopsy: FMP stable failed for %s: %s", sym, e)

            if not bars:
                try:
                    bars = await self._fetch_fmp_v3(client, sym, start_date, end_date)
                except Exception as e:
                    logger.debug("trade_autopsy: FMP v3 failed for %s: %s", sym, e)

            if not bars and self.polygon_key:
                try:
                    bars = await self._fetch_polygon(client, sym, start_date, end_date)
                    if bars:
                        self.stats["polygon_fallbacks"] += 1
                except Exception as e:
                    logger.debug("trade_autopsy: Polygon fallback failed for %s: %s", sym, e)

            if bars:
                series = OHLCVSeries.from_bars(sym, bars)
                compact = [
                    {
                        "date": series.dates[i],
                        "open": series.opens[i],
                        "high": series.highs[i],
                        "low": series.lows[i],
                        "close": series.closes[i],
                        "volume": series.volumes[i],
                    }
                    for i in range(len(series))
                ]
                self._write_cache(sym, start_date, end_date, compact)
                return sym, series

            return sym, None

    async def fetch_many(
        self,
        symbols: Iterable[str],
        start_date: str,
        end_date: str,
    ) -> Dict[str, OHLCVSeries]:
        t0 = time.perf_counter()
        uniq = sorted({_sanitize_symbol(s) for s in symbols if _sanitize_symbol(s)})
        self.stats["symbols_requested"] = len(uniq)
        if not uniq:
            return {}

        sem = asyncio.Semaphore(self.concurrency)
        out: Dict[str, OHLCVSeries] = {}

        async with httpx.AsyncClient(timeout=20.0, limits=httpx.Limits(max_connections=16)) as client:
            tasks = [self._fetch_symbol(sem, client, sym, start_date, end_date) for sym in uniq]
            results = await asyncio.gather(*tasks, return_exceptions=True)

        failed: List[str] = []
        for res in results:
            if isinstance(res, Exception):
                continue
            sym, series = res
            if series is not None and len(series) > 0:
                out[sym] = series
            else:
                failed.append(sym)

        self.stats["symbols_loaded"] = len(out)
        self.stats["failed_symbols"] = failed
        self.stats["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
        return out


# ── Step 1: Normalization & FIFO Lot Reconstruction ──────────────────────────

@dataclass
class NormalizedTrade:
    id: str
    symbol: str
    side: str  # "BUY" | "SELL"
    quantity: float
    price: float
    amount: float
    timestamp: datetime
    trade_date: str  # YYYY-MM-DD
    broker: str
    fee: float = 0.0


@dataclass
class OpenLot:
    lot_id: str
    symbol: str
    broker: str
    entry_ts: datetime
    entry_date: str
    quantity_remaining: float
    orig_quantity: float
    entry_price: float
    fee_per_share: float = 0.0


@dataclass
class ClosedTrade:
    trade_id: str
    symbol: str
    broker: str
    quantity: float
    entry_ts: datetime
    exit_ts: datetime
    entry_date: str
    exit_date: str
    entry_price: float
    exit_price: float
    cost_basis: float
    proceeds: float
    fees: float
    pnl_dollars: float
    return_pct: float
    holding_days: int
    # Enriched market context (populated in Step 2)
    holding_trading_days: Optional[int] = None
    mfe_pct: Optional[float] = None
    mae_pct: Optional[float] = None
    profit_capture_ratio: Optional[float] = None
    entry_day_gap_pct: Optional[float] = None
    entry_day_intraday_pct: Optional[float] = None
    entry_day_change_pct: Optional[float] = None
    entry_vs_prev_close_pct: Optional[float] = None
    entry_rvol: Optional[float] = None
    pre_entry_5d_return_pct: Optional[float] = None
    spy_return_pct: Optional[float] = None
    alpha_pct: Optional[float] = None
    alpha_dollars: Optional[float] = None
    post_exit_5d_return_pct: Optional[float] = None
    post_exit_20d_return_pct: Optional[float] = None
    size_vs_median: Optional[float] = None
    is_oversized: bool = False
    days_since_last_loss: Optional[int] = None
    last_closed_trade_pnl: Optional[float] = None
    consecutive_prior_losses: int = 0
    is_post_loss_entry: bool = False
    is_revenge_oversized: bool = False
    same_symbol_revenge: bool = False
    is_chasing_green: bool = False
    is_chasing_intraday: bool = False
    is_chasing_5d: bool = False
    holding_bucket: str = "intraday_short"
    is_panic_sold_bottom: bool = False
    is_early_winner_cut: bool = False
    is_good_stop: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "trade_id": self.trade_id,
            "symbol": self.symbol,
            "broker": self.broker,
            "quantity": _round_opt(self.quantity, 6),
            "entry_date": self.entry_date,
            "exit_date": self.exit_date,
            "entry_price": _round_opt(self.entry_price, 4),
            "exit_price": _round_opt(self.exit_price, 4),
            "cost_basis": _round_opt(self.cost_basis, 2),
            "proceeds": _round_opt(self.proceeds, 2),
            "fees": _round_opt(self.fees, 2),
            "pnl_dollars": _round_opt(self.pnl_dollars, 2),
            "return_pct": _round_opt(self.return_pct, 2),
            "holding_days": self.holding_days,
            "holding_trading_days": self.holding_trading_days,
            "holding_bucket": self.holding_bucket,
            "mfe_pct": _round_opt(self.mfe_pct, 2),
            "mae_pct": _round_opt(self.mae_pct, 2),
            "profit_capture_ratio": _round_opt(self.profit_capture_ratio, 3),
            "entry_day_gap_pct": _round_opt(self.entry_day_gap_pct, 2),
            "entry_day_intraday_pct": _round_opt(self.entry_day_intraday_pct, 2),
            "entry_day_change_pct": _round_opt(self.entry_day_change_pct, 2),
            "entry_vs_prev_close_pct": _round_opt(self.entry_vs_prev_close_pct, 2),
            "entry_rvol": _round_opt(self.entry_rvol, 2),
            "pre_entry_5d_return_pct": _round_opt(self.pre_entry_5d_return_pct, 2),
            "spy_return_pct": _round_opt(self.spy_return_pct, 2),
            "alpha_pct": _round_opt(self.alpha_pct, 2),
            "alpha_dollars": _round_opt(self.alpha_dollars, 2),
            "post_exit_5d_return_pct": _round_opt(self.post_exit_5d_return_pct, 2),
            "post_exit_20d_return_pct": _round_opt(self.post_exit_20d_return_pct, 2),
            "size_vs_median": _round_opt(self.size_vs_median, 2),
            "is_oversized": self.is_oversized,
            "days_since_last_loss": self.days_since_last_loss,
            "last_closed_trade_pnl": _round_opt(self.last_closed_trade_pnl, 2),
            "consecutive_prior_losses": self.consecutive_prior_losses,
            "is_post_loss_entry": self.is_post_loss_entry,
            "is_revenge_oversized": self.is_revenge_oversized,
            "same_symbol_revenge": self.same_symbol_revenge,
            "is_chasing_green": self.is_chasing_green,
            "is_panic_sold_bottom": self.is_panic_sold_bottom,
            "is_early_winner_cut": self.is_early_winner_cut,
            "is_good_stop": self.is_good_stop,
        }


def normalize_trades(raw_trades: Sequence[Dict[str, Any]]) -> Tuple[List[NormalizedTrade], int]:
    """Normalize unified trades, handling negative SnapTrade SELL quantities."""
    normalized: List[NormalizedTrade] = []
    skipped = 0
    for idx, t in enumerate(raw_trades):
        if not isinstance(t, dict):
            skipped += 1
            continue
        sym = _sanitize_symbol(t.get("symbol") or "")
        side = str(t.get("side") or t.get("transaction_type") or "").strip().upper()
        if not sym or side not in ("BUY", "SELL"):
            skipped += 1
            continue
        qty = abs(_safe_float(t.get("quantity")))
        price = abs(_safe_float(t.get("price")))
        if qty <= 1e-9 or price <= 1e-9:
            skipped += 1
            continue
        ts = _parse_timestamp(t.get("date") or t.get("transaction_date"))
        if ts is None:
            skipped += 1
            continue
        raw_amount = abs(_safe_float(t.get("amount")))
        amount = raw_amount if raw_amount > 0 else qty * price
        fee = abs(_safe_float(t.get("fee"), 0.0))
        broker = str(t.get("broker") or "unknown")
        tid = str(t.get("id") or f"{sym}-{side}-{idx}")
        normalized.append(
            NormalizedTrade(
                id=tid,
                symbol=sym,
                side=side,
                quantity=qty,
                price=price,
                amount=amount,
                timestamp=ts,
                trade_date=_iso_date(ts),
                broker=broker,
                fee=fee,
            )
        )
    # Deterministic chronological sort: BUY before SELL if exact same timestamp
    normalized.sort(key=lambda x: (x.timestamp, 0 if x.side == "BUY" else 1, x.id))
    return normalized, skipped


def reconstruct_fifo_trades(
    trades: Sequence[NormalizedTrade],
) -> Tuple[List[ClosedTrade], List[OpenLot], List[Dict[str, Any]]]:
    """Match BUY and SELL executions via strict per-symbol FIFO.

    Unmatched SELL shares (typically positions opened prior to the brokerage
    sync window) are tracked separately in `unmatched_sells` rather than
    fabricating synthetic short positions.
    """
    queues: Dict[str, deque[OpenLot]] = defaultdict(deque)
    closed: List[ClosedTrade] = []
    unmatched_sells: List[Dict[str, Any]] = []
    match_counter = 0

    for t in trades:
        if t.side == "BUY":
            fee_per_share = t.fee / t.quantity if t.quantity > 0 else 0.0
            queues[t.symbol].append(
                OpenLot(
                    lot_id=t.id,
                    symbol=t.symbol,
                    broker=t.broker,
                    entry_ts=t.timestamp,
                    entry_date=t.trade_date,
                    quantity_remaining=t.quantity,
                    orig_quantity=t.quantity,
                    entry_price=t.price,
                    fee_per_share=fee_per_share,
                )
            )
        else:  # SELL
            rem_sell = t.quantity
            sell_fee_per_share = t.fee / t.quantity if t.quantity > 0 else 0.0
            q = queues[t.symbol]
            while rem_sell > 1e-9 and q:
                lot = q[0]
                matched = min(rem_sell, lot.quantity_remaining)
                cost_basis = matched * lot.entry_price
                proceeds = matched * t.price
                fees = matched * (lot.fee_per_share + sell_fee_per_share)
                pnl = proceeds - cost_basis - fees
                ret_pct = (pnl / cost_basis * 100.0) if cost_basis > 0 else 0.0
                hold_days = max(0, (t.timestamp.date() - lot.entry_ts.date()).days)

                match_counter += 1
                closed.append(
                    ClosedTrade(
                        trade_id=f"rt_{match_counter}_{t.symbol}",
                        symbol=t.symbol,
                        broker=t.broker,
                        quantity=matched,
                        entry_ts=lot.entry_ts,
                        exit_ts=t.timestamp,
                        entry_date=lot.entry_date,
                        exit_date=t.trade_date,
                        entry_price=lot.entry_price,
                        exit_price=t.price,
                        cost_basis=cost_basis,
                        proceeds=proceeds,
                        fees=fees,
                        pnl_dollars=pnl,
                        return_pct=ret_pct,
                        holding_days=hold_days,
                    )
                )

                lot.quantity_remaining -= matched
                rem_sell -= matched
                if lot.quantity_remaining <= 1e-9:
                    q.popleft()

            if rem_sell > 1e-9:
                unmatched_sells.append({
                    "id": t.id,
                    "symbol": t.symbol,
                    "date": t.trade_date,
                    "unmatched_quantity": round(rem_sell, 6),
                    "price": round(t.price, 4),
                    "proceeds": round(rem_sell * t.price, 2),
                })

    open_lots: List[OpenLot] = []
    for sym in sorted(queues.keys()):
        for lot in queues[sym]:
            if lot.quantity_remaining > 1e-9:
                open_lots.append(lot)

    # Order closed trades chronologically by entry_ts, then exit_ts
    closed.sort(key=lambda c: (c.entry_ts, c.exit_ts, c.trade_id))
    return closed, open_lots, unmatched_sells


# ── Step 2: Market-Context Enrichment ────────────────────────────────────────

def _holding_bucket(holding_days: int) -> str:
    if holding_days <= 3:
        return "intraday_short"
    if holding_days <= 15:
        return "swing_4_15d"
    return "position_15d_plus"


def _compute_spy_window_return(
    spy: Optional[OHLCVSeries], entry_date: str, exit_date: str
) -> Optional[float]:
    if spy is None or len(spy) == 0:
        return None
    ei = spy.index_on_or_before(entry_date)
    xi = spy.index_on_or_before(exit_date)
    if ei is None or xi is None:
        return None
    if xi == ei:
        # Same-day trade: use SPY intraday open-to-close move
        o = spy.opens[ei]
        c = spy.closes[ei]
        return ((c - o) / o * 100.0) if o > 0 else 0.0
    c_start = spy.closes[ei]
    c_end = spy.closes[xi]
    return ((c_end - c_start) / c_start * 100.0) if c_start > 0 else None


def enrich_closed_trades(
    closed: List[ClosedTrade],
    ohlcv_map: Dict[str, OHLCVSeries],
    benchmark: str = DEFAULT_BENCHMARK,
) -> Dict[str, Any]:
    """Attach full OHLCV, SPY alpha, post-exit drift, sizing, and tilt context."""
    spy = ohlcv_map.get(benchmark.upper())
    costs = [c.cost_basis for c in closed if c.cost_basis > 0]
    median_size = float(np.median(costs)) if costs else 0.0

    # For tilt detection, sort closed trades by exit_ts so we know what losses
    # were already realized strictly before each trade's entry_ts.
    closed_by_exit = sorted(closed, key=lambda c: (c.exit_ts, c.trade_id))
    exit_timestamps = [c.exit_ts for c in closed_by_exit]

    enriched_with_ohlcv = 0

    for tr in closed:
        tr.holding_bucket = _holding_bucket(tr.holding_days)

        # Sizing vs median
        if median_size > 0:
            tr.size_vs_median = tr.cost_basis / median_size
            tr.is_oversized = tr.size_vs_median > OVERSIZE_MEDIAN_MULTIPLIER

        # Prior realized trades (strictly exited before this trade entered)
        prior_end_idx = bisect.bisect_left(exit_timestamps, tr.entry_ts)
        if prior_end_idx > 0:
            prior_trades = closed_by_exit[:prior_end_idx]
            last_closed = prior_trades[-1]
            tr.last_closed_trade_pnl = last_closed.pnl_dollars

            # Consecutive prior losses immediately preceding this entry
            consec = 0
            for pt in reversed(prior_trades):
                if pt.pnl_dollars < 0:
                    consec += 1
                else:
                    break
            tr.consecutive_prior_losses = consec

            # Most recent realized loss (overall and same-symbol)
            last_loss = next((pt for pt in reversed(prior_trades) if pt.pnl_dollars < 0), None)
            if last_loss is not None:
                tdays = (
                    spy.trading_days_between(last_loss.exit_date, tr.entry_date)
                    if spy is not None
                    else None
                )
                if tdays is None:
                    # Fallback: approximate trading days from calendar days
                    cal = max(0, (tr.entry_ts.date() - last_loss.exit_ts.date()).days)
                    tdays = int(round(cal * 5 / 7))
                tr.days_since_last_loss = tdays
                tr.is_post_loss_entry = tdays <= TILT_TRADING_DAYS_WINDOW
                tr.is_revenge_oversized = tr.is_post_loss_entry and tr.is_oversized

            last_sym_loss = next(
                (pt for pt in reversed(prior_trades) if pt.symbol == tr.symbol and pt.pnl_dollars < 0),
                None,
            )
            if last_sym_loss is not None:
                sym_tdays = (
                    spy.trading_days_between(last_sym_loss.exit_date, tr.entry_date)
                    if spy is not None
                    else max(0, (tr.entry_ts.date() - last_sym_loss.exit_ts.date()).days)
                )
                if sym_tdays is not None and sym_tdays <= TILT_TRADING_DAYS_WINDOW:
                    tr.same_symbol_revenge = True

        # SPY benchmark over exact same holding window
        spy_ret = _compute_spy_window_return(spy, tr.entry_date, tr.exit_date)
        if spy_ret is not None:
            tr.spy_return_pct = spy_ret
            tr.alpha_pct = tr.return_pct - spy_ret
            tr.alpha_dollars = tr.pnl_dollars - (tr.cost_basis * spy_ret / 100.0)

        # Symbol OHLCV enrichment
        series = ohlcv_map.get(tr.symbol)
        if series is None or len(series) == 0:
            continue

        ei = series.index_on_or_before(tr.entry_date)
        xi = series.index_on_or_before(tr.exit_date)
        if ei is None or xi is None:
            continue
        enriched_with_ohlcv += 1

        tr.holding_trading_days = max(0, xi - ei)
        tr.holding_bucket = _holding_bucket(tr.holding_trading_days)

        # Entry-day market context
        open_e = series.opens[ei]
        close_e = series.closes[ei]
        vol_e = series.volumes[ei]

        if open_e > 0:
            tr.entry_day_intraday_pct = (close_e - open_e) / open_e * 100.0

        if ei >= 1:
            prev_close = series.closes[ei - 1]
            if prev_close > 0:
                tr.entry_day_gap_pct = (open_e - prev_close) / prev_close * 100.0
                tr.entry_day_change_pct = (close_e - prev_close) / prev_close * 100.0
                tr.entry_vs_prev_close_pct = (tr.entry_price - prev_close) / prev_close * 100.0

        # 20-day average volume strictly before entry day
        if ei >= 5:
            win_start = max(0, ei - 20)
            prior_vols = [v for v in series.volumes[win_start:ei] if v > 0]
            if prior_vols and vol_e > 0:
                avg_vol = sum(prior_vols) / len(prior_vols)
                if avg_vol > 0:
                    tr.entry_rvol = vol_e / avg_vol

        # 5-trading-day pre-entry run-up strictly prior to entry day (prev_close / close[ei-6] - 1)
        if ei >= 6:
            c_prev = series.closes[ei - 1]
            c_5d_ago = series.closes[ei - 6]
            if c_5d_ago > 0:
                tr.pre_entry_5d_return_pct = (c_prev - c_5d_ago) / c_5d_ago * 100.0

        # Chasing green days flags
        # Use entry_vs_prev_close_pct or entry_day_change_pct > +4%, or 5d run-up > +10%
        intraday_chase = (
            (tr.entry_vs_prev_close_pct is not None and tr.entry_vs_prev_close_pct > CHASE_DAY_PCT_THRESHOLD)
            or (tr.entry_day_change_pct is not None and tr.entry_day_change_pct > CHASE_DAY_PCT_THRESHOLD)
        )
        runup_chase = (
            tr.pre_entry_5d_return_pct is not None
            and tr.pre_entry_5d_return_pct > CHASE_5D_PCT_THRESHOLD
        )
        tr.is_chasing_intraday = intraday_chase
        tr.is_chasing_5d = runup_chase
        tr.is_chasing_green = intraday_chase or runup_chase

        # MFE & MAE across holding window [ei, xi]
        lo_idx, hi_idx = min(ei, xi), max(ei, xi)
        win_highs = series.highs[lo_idx : hi_idx + 1]
        win_lows = series.lows[lo_idx : hi_idx + 1]
        if win_highs and win_lows and tr.entry_price > 0:
            max_high = max(max(win_highs), tr.entry_price, tr.exit_price)
            min_low = min(min(win_lows), tr.entry_price, tr.exit_price)
            tr.mfe_pct = (max_high - tr.entry_price) / tr.entry_price * 100.0
            tr.mae_pct = (min_low - tr.entry_price) / tr.entry_price * 100.0
            if tr.mfe_pct > 0.5:
                tr.profit_capture_ratio = tr.return_pct / tr.mfe_pct

        # Post-exit regret / relief (+5d and +20d trading sessions after exit)
        if xi + 5 < len(series) and tr.exit_price > 0:
            tr.post_exit_5d_return_pct = (series.closes[xi + 5] - tr.exit_price) / tr.exit_price * 100.0
        if xi + 20 < len(series) and tr.exit_price > 0:
            tr.post_exit_20d_return_pct = (series.closes[xi + 20] - tr.exit_price) / tr.exit_price * 100.0

        # Exit timing classifications
        if tr.pnl_dollars < 0:
            if (
                (tr.post_exit_5d_return_pct is not None and tr.post_exit_5d_return_pct >= PANIC_REBOUND_5D_PCT)
                or (tr.post_exit_20d_return_pct is not None and tr.post_exit_20d_return_pct >= PANIC_REBOUND_20D_PCT)
            ):
                tr.is_panic_sold_bottom = True
            elif tr.post_exit_20d_return_pct is not None and tr.post_exit_20d_return_pct <= GOOD_STOP_20D_PCT:
                tr.is_good_stop = True
        elif tr.pnl_dollars > 0:
            if tr.post_exit_20d_return_pct is not None and tr.post_exit_20d_return_pct >= EARLY_CUT_20D_PCT:
                tr.is_early_winner_cut = True

    return {
        "median_position_size": _round_opt(median_size, 2),
        "enriched_with_ohlcv": enriched_with_ohlcv,
        "total_closed": len(closed),
    }


def mark_open_lots(
    open_lots: List[OpenLot],
    ohlcv_map: Dict[str, OHLCVSeries],
    benchmark: str = DEFAULT_BENCHMARK,
    as_of_date: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Mark still-open FIFO lots to market using latest available daily close."""
    spy = ohlcv_map.get(benchmark.upper())
    ref_date_str = as_of_date or date.today().isoformat()
    ref_date_obj = date.fromisoformat(ref_date_str)
    out: List[Dict[str, Any]] = []

    for lot in open_lots:
        series = ohlcv_map.get(lot.symbol)
        cost_basis = lot.quantity_remaining * lot.entry_price
        mark_date, mark_price = (series.latest_close(as_of_date) if series else (None, None))
        if mark_price is None:
            mark_price = lot.entry_price
            mark_date = lot.entry_date

        mkt_val = lot.quantity_remaining * mark_price
        unreal_pnl = mkt_val - cost_basis
        unreal_ret = (unreal_pnl / cost_basis * 100.0) if cost_basis > 0 else 0.0
        hold_days = max(0, (ref_date_obj - lot.entry_ts.date()).days)

        mfe_pct = None
        mae_pct = None
        if series is not None and len(series) > 0:
            ei = series.index_on_or_before(lot.entry_date)
            li = series.index_on_or_before(mark_date) if mark_date else len(series) - 1
            if ei is not None and li is not None and li >= ei and lot.entry_price > 0:
                max_h = max(max(series.highs[ei : li + 1]), lot.entry_price)
                min_l = min(min(series.lows[ei : li + 1]), lot.entry_price)
                mfe_pct = (max_h - lot.entry_price) / lot.entry_price * 100.0
                mae_pct = (min_l - lot.entry_price) / lot.entry_price * 100.0

        spy_ret = _compute_spy_window_return(spy, lot.entry_date, mark_date or ref_date_str)
        alpha_pct = (unreal_ret - spy_ret) if spy_ret is not None else None
        alpha_dollars = (
            unreal_pnl - (cost_basis * spy_ret / 100.0) if spy_ret is not None else None
        )

        out.append({
            "lot_id": lot.lot_id,
            "symbol": lot.symbol,
            "broker": lot.broker,
            "entry_date": lot.entry_date,
            "quantity": _round_opt(lot.quantity_remaining, 6),
            "entry_price": _round_opt(lot.entry_price, 4),
            "current_price": _round_opt(mark_price, 4),
            "mark_date": mark_date,
            "cost_basis": _round_opt(cost_basis, 2),
            "market_value": _round_opt(mkt_val, 2),
            "unrealized_pnl_dollars": _round_opt(unreal_pnl, 2),
            "unrealized_return_pct": _round_opt(unreal_ret, 2),
            "holding_days": hold_days,
            "mfe_pct": _round_opt(mfe_pct, 2),
            "mae_pct": _round_opt(mae_pct, 2),
            "spy_return_pct": _round_opt(spy_ret, 2),
            "alpha_pct": _round_opt(alpha_pct, 2),
            "alpha_dollars": _round_opt(alpha_dollars, 2),
        })
    return out


# ── Step 3: Statistical Bucket Helpers & Behavioral Leak Detector ────────────

def _bootstrap_mean_ci(values: List[float], n_boot: int = 1500, seed: int = 42) -> Tuple[Optional[float], Optional[float]]:
    if len(values) < 2:
        return None, None
    arr = np.asarray(values, dtype=float)
    if np.allclose(arr, arr[0]):
        v = float(arr[0])
        return v, v
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(arr), size=(n_boot, len(arr)))
    means = arr[idx].mean(axis=1)
    lo, hi = np.percentile(means, [2.5, 97.5])
    return float(lo), float(hi)


def _confidence_assessment(n: int, p_value: Optional[float]) -> Tuple[str, str]:
    if n == 0:
        return "insufficient", "No trades observed in this bucket."
    if n < 5:
        return (
            "insufficient",
            f"Very small sample (n={n}) — directional only; need >=10 trades for statistical confidence.",
        )
    if n < 10:
        p_txt = f", p={p_value:.3f}" if p_value is not None else ""
        return (
            "low",
            f"Small sample (n={n}{p_txt}) — early pattern; monitor across more trades before hard-blocking.",
        )
    if p_value is not None and p_value < 0.05:
        return "high", f"Statistically significant pattern (n={n}, p={p_value:.4f} < 0.05)."
    if p_value is not None and p_value < 0.10:
        return "moderate", f"Moderately significant pattern (n={n}, p={p_value:.3f} < 0.10)."
    p_txt = f", p={p_value:.3f}" if p_value is not None else ""
    return (
        "low",
        f"Observable dollar impact (n={n}{p_txt}), though variance is high; track for stability.",
    )


def _bucket_stats(
    bucket: List[ClosedTrade],
    complement: Optional[List[ClosedTrade]] = None,
) -> Dict[str, Any]:
    n = len(bucket)
    if n == 0:
        conf, note = _confidence_assessment(0, None)
        return {
            "n": 0,
            "win_rate_pct": None,
            "total_pnl_dollars": 0.0,
            "avg_pnl_dollars": None,
            "avg_return_pct": None,
            "median_return_pct": None,
            "return_ci_95": [None, None],
            "avg_alpha_pct": None,
            "total_alpha_dollars": 0.0,
            "alpha_ci_95": [None, None],
            "avg_holding_days": None,
            "avg_size_dollars": None,
            "p_value_vs_zero": None,
            "p_value_vs_baseline": None,
            "p_value": None,
            "confidence_level": conf,
            "confidence_note": note,
        }

    pnls = [t.pnl_dollars for t in bucket]
    rets = [t.return_pct for t in bucket]
    alphas = [t.alpha_pct for t in bucket if t.alpha_pct is not None]
    alpha_dollars = [t.alpha_dollars for t in bucket if t.alpha_dollars is not None]
    holds = [t.holding_days for t in bucket]
    sizes = [t.cost_basis for t in bucket]
    wins = sum(1 for p in pnls if p > 0)

    # One-sample t-test on returns vs 0
    p_zero: Optional[float] = None
    if n >= 2 and float(np.ptp(rets)) > 1e-7:
        _, pv = scipy_stats.ttest_1samp(rets, 0.0)
        if math.isfinite(float(pv)):
            p_zero = float(pv)

    # Two-sample Welch t-test comparing bucket vs complement (non-bucket baseline)
    p_vs_base: Optional[float] = None
    if complement and n >= 2 and len(complement) >= 2:
        base_rets = [t.return_pct for t in complement]
        v1 = float(np.var(rets, ddof=1))
        v2 = float(np.var(base_rets, ddof=1))
        se2 = (v1 / n) + (v2 / len(base_rets))
        if se2 > 1e-12:
            if v1 > 1e-12 and v2 > 1e-12:
                _, pv2 = scipy_stats.ttest_ind(rets, base_rets, equal_var=False)
                if math.isfinite(float(pv2)):
                    p_vs_base = float(pv2)
            else:
                # One sample is near-constant: compute Welch's t directly without scipy cancellation warning
                t_stat = (float(np.mean(rets)) - float(np.mean(base_rets))) / math.sqrt(se2)
                df = (n - 1) if v1 > 1e-12 else (len(base_rets) - 1)
                pv2 = float(2.0 * scipy_stats.t.sf(abs(t_stat), df=max(1, df)))
                if math.isfinite(pv2):
                    p_vs_base = pv2

    # Primary p-value: statistical significance either vs zero expectation OR vs user's own complement.
    # (Using min prevents a second leak in the complement from masking a clearly losing bucket.)
    candidates_p = [p for p in (p_zero, p_vs_base) if p is not None]
    primary_p = min(candidates_p) if candidates_p else None
    conf, note = _confidence_assessment(n, primary_p)

    ret_lo, ret_hi = _bootstrap_mean_ci(rets)
    alp_lo, alp_hi = _bootstrap_mean_ci(alphas) if len(alphas) >= 2 else (None, None)

    return {
        "n": n,
        "win_rate_pct": _round_opt(wins / n * 100.0, 1),
        "total_pnl_dollars": _round_opt(sum(pnls), 2),
        "avg_pnl_dollars": _round_opt(float(np.mean(pnls)), 2),
        "avg_return_pct": _round_opt(float(np.mean(rets)), 2),
        "median_return_pct": _round_opt(float(np.median(rets)), 2),
        "return_ci_95": [_round_opt(ret_lo, 2), _round_opt(ret_hi, 2)],
        "avg_alpha_pct": _round_opt(float(np.mean(alphas)), 2) if alphas else None,
        "total_alpha_dollars": _round_opt(sum(alpha_dollars), 2) if alpha_dollars else 0.0,
        "alpha_ci_95": [_round_opt(alp_lo, 2), _round_opt(alp_hi, 2)],
        "avg_holding_days": _round_opt(float(np.mean(holds)), 1),
        "avg_size_dollars": _round_opt(float(np.mean(sizes)), 2),
        "p_value_vs_zero": _round_opt(p_zero, 4),
        "p_value_vs_baseline": _round_opt(p_vs_base, 4),
        "p_value": _round_opt(primary_p, 4),
        "confidence_level": conf,
        "confidence_note": note,
    }


def analyze_behavioral_buckets(
    closed: List[ClosedTrade],
    median_position_size: float,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]], Dict[str, Any]]:
    """Compute all 6 behavioral buckets, ranked Top Dollar Leaks, and Personal Edge."""

    # 1. Chasing Green Days
    chasing = [t for t in closed if t.is_chasing_green]
    non_chasing = [t for t in closed if not t.is_chasing_green]
    chasing_intraday = [t for t in closed if t.is_chasing_intraday]
    chasing_5d = [t for t in closed if t.is_chasing_5d]
    high_rvol_chase = [
        t for t in chasing if t.entry_rvol is not None and t.entry_rvol >= HIGH_RVOL_THRESHOLD
    ]
    chasing_section = {
        "chasing": _bucket_stats(chasing, non_chasing),
        "non_chasing": _bucket_stats(non_chasing, chasing),
        "sub_buckets": {
            "intraday_gt_4pct": _bucket_stats(chasing_intraday),
            "five_day_runup_gt_10pct": _bucket_stats(chasing_5d),
            "high_rvol_chase_ge_2x": _bucket_stats(high_rvol_chase),
        },
    }

    # 2. Tilt / Post-Loss Entries
    tilt = [t for t in closed if t.is_post_loss_entry]
    calm = [t for t in closed if not t.is_post_loss_entry]
    tilt_oversized = [t for t in closed if t.is_revenge_oversized]
    same_sym_revenge = [t for t in closed if t.same_symbol_revenge]
    tilt_section = {
        "post_loss_entries": _bucket_stats(tilt, calm),
        "calm_entries": _bucket_stats(calm, tilt),
        "sub_buckets": {
            "tilt_and_oversized": _bucket_stats(tilt_oversized, calm),
            "same_symbol_revenge": _bucket_stats(same_sym_revenge, calm),
        },
    }

    # 3. Disposition Effect (holding winners vs losers)
    winners = [t for t in closed if t.pnl_dollars > 0]
    losers = [t for t in closed if t.pnl_dollars < 0]
    win_avg_hold = float(np.mean([t.holding_days for t in winners])) if winners else None
    loss_avg_hold = float(np.mean([t.holding_days for t in losers])) if losers else None
    win_med_hold = float(np.median([t.holding_days for t in winners])) if winners else 0.0
    loss_med_hold = float(np.median([t.holding_days for t in losers])) if losers else 0.0
    hold_ratio = (
        loss_avg_hold / max(win_avg_hold, 0.5)
        if (win_avg_hold is not None and loss_avg_hold is not None)
        else None
    )
    avg_win_ret = float(np.mean([t.return_pct for t in winners])) if winners else None
    avg_loss_ret = float(np.mean([t.return_pct for t in losers])) if losers else None
    payoff_ratio = (
        avg_win_ret / abs(avg_loss_ret)
        if (avg_win_ret is not None and avg_loss_ret is not None and abs(avg_loss_ret) > 1e-6)
        else None
    )
    # Bag-held losers: losers held significantly longer than typical winner (or >15d with <-8% loss)
    bag_hold_threshold_days = max(15, int(round(win_med_hold * 2.0))) if winners else 15
    bag_held_losers = [
        t for t in losers if t.holding_days >= bag_hold_threshold_days and t.return_pct <= -5.0
    ]
    normal_losers = [t for t in losers if t not in bag_held_losers]
    # Counterfactual stop-loss savings: if bag-held losers had been cut at -8% (or avg normal loser return)
    stop_cap_pct = -8.0
    bag_hold_excess_cost = sum(
        max(0.0, (-t.pnl_dollars) - (t.cost_basis * abs(stop_cap_pct) / 100.0))
        for t in bag_held_losers
    )
    winner_post_20d = [
        t.post_exit_20d_return_pct for t in winners if t.post_exit_20d_return_pct is not None
    ]
    loser_maes = [t.mae_pct for t in losers if t.mae_pct is not None]
    has_disposition_bias = bool(
        hold_ratio is not None
        and hold_ratio >= 1.5
        and len(winners) >= 3
        and len(losers) >= 3
        and (payoff_ratio is None or payoff_ratio < 1.0)
    )

    # Mann-Whitney U test on loser vs winner holding days
    disp_p: Optional[float] = None
    if len(winners) >= 3 and len(losers) >= 3:
        try:
            _, pv = scipy_stats.mannwhitneyu(
                [t.holding_days for t in losers],
                [t.holding_days for t in winners],
                alternative="greater",
            )
            if math.isfinite(float(pv)):
                disp_p = float(pv)
        except Exception:
            pass
    disp_conf, disp_note = _confidence_assessment(len(bag_held_losers) or len(losers), disp_p)

    disposition_section = {
        "winner_count": len(winners),
        "loser_count": len(losers),
        "winner_avg_hold_days": _round_opt(win_avg_hold, 1),
        "loser_avg_hold_days": _round_opt(loss_avg_hold, 1),
        "winner_median_hold_days": _round_opt(win_med_hold, 1),
        "loser_median_hold_days": _round_opt(loss_med_hold, 1),
        "loser_to_winner_hold_ratio": _round_opt(hold_ratio, 2),
        "avg_winner_return_pct": _round_opt(avg_win_ret, 2),
        "avg_loser_return_pct": _round_opt(avg_loss_ret, 2),
        "payoff_ratio": _round_opt(payoff_ratio, 2),
        "winner_avg_post_exit_20d_pct": (
            _round_opt(float(np.mean(winner_post_20d)), 2) if winner_post_20d else None
        ),
        "loser_avg_mae_pct": _round_opt(float(np.mean(loser_maes)), 2) if loser_maes else None,
        "bag_hold_threshold_days": bag_hold_threshold_days,
        "bag_held_losers": _bucket_stats(bag_held_losers, normal_losers),
        "estimated_stop_cap_savings_dollars": _round_opt(bag_hold_excess_cost, 2),
        "has_disposition_bias": has_disposition_bias,
        "hold_asymmetry_p_value": _round_opt(disp_p, 4),
        "confidence_level": disp_conf,
        "confidence_note": disp_note,
    }

    # 4. Holding-Period Edge
    hp_groups = {
        "intraday_short": [t for t in closed if t.holding_bucket == "intraday_short"],
        "swing_4_15d": [t for t in closed if t.holding_bucket == "swing_4_15d"],
        "position_15d_plus": [t for t in closed if t.holding_bucket == "position_15d_plus"],
    }
    hp_labels = {
        "intraday_short": "Intraday / 1–3d",
        "swing_4_15d": "Swing 4–15d",
        "position_15d_plus": "Position 15d+",
    }
    holding_section: Dict[str, Any] = {}
    for k, grp in hp_groups.items():
        comp = [t for t in closed if t.holding_bucket != k]
        holding_section[k] = {
            "label": hp_labels[k],
            **_bucket_stats(grp, comp),
        }

    # 5. Over-Concentration / Sizing Errors
    oversized = [t for t in closed if t.is_oversized]
    normal_sized = [t for t in closed if not t.is_oversized]
    actual_total_pnl = sum(t.pnl_dollars for t in closed)
    equal_weight_pnl = (
        sum(median_position_size * (t.return_pct / 100.0) for t in closed)
        if median_position_size > 0
        else actual_total_pnl
    )
    sizing_alpha_dollars = actual_total_pnl - equal_weight_pnl
    size_ret_corr: Optional[float] = None
    size_ret_p: Optional[float] = None
    if len(closed) >= 5:
        sizes_arr = np.asarray([t.cost_basis for t in closed], dtype=float)
        rets_arr = np.asarray([t.return_pct for t in closed], dtype=float)
        if np.std(sizes_arr) > 1e-9 and np.std(rets_arr) > 1e-9:
            rho, pv = scipy_stats.spearmanr(sizes_arr, rets_arr)
            if math.isfinite(float(rho)):
                size_ret_corr = float(rho)
            if math.isfinite(float(pv)):
                size_ret_p = float(pv)

    sizing_section = {
        "median_position_size": _round_opt(median_position_size, 2),
        "oversize_threshold_dollars": _round_opt(median_position_size * OVERSIZE_MEDIAN_MULTIPLIER, 2),
        "oversized": _bucket_stats(oversized, normal_sized),
        "normal_sized": _bucket_stats(normal_sized, oversized),
        "equal_weight_counterfactual_pnl": _round_opt(equal_weight_pnl, 2),
        "sizing_alpha_dollars": _round_opt(sizing_alpha_dollars, 2),
        "size_return_spearman_rho": _round_opt(size_ret_corr, 3),
        "size_return_p_value": _round_opt(size_ret_p, 4),
    }

    # 6. Exit Timing (post-exit 5d & 20d drift)
    with_5d = [t for t in closed if t.post_exit_5d_return_pct is not None]
    with_20d = [t for t in closed if t.post_exit_20d_return_pct is not None]
    panic_bottoms = [t for t in closed if t.is_panic_sold_bottom]
    early_cuts = [t for t in closed if t.is_early_winner_cut]
    good_stops = [t for t in closed if t.is_good_stop]

    loser_5d = [t.post_exit_5d_return_pct for t in with_5d if t.pnl_dollars < 0]
    loser_20d = [t.post_exit_20d_return_pct for t in with_20d if t.pnl_dollars < 0]
    winner_5d = [t.post_exit_5d_return_pct for t in with_5d if t.pnl_dollars > 0]
    winner_20d = [t.post_exit_20d_return_pct for t in with_20d if t.pnl_dollars > 0]

    # Missed rebound dollars on panic-sold bottoms (proceeds * 20d or 5d rebound)
    panic_missed_dollars = sum(
        t.proceeds
        * max(t.post_exit_20d_return_pct or 0.0, t.post_exit_5d_return_pct or 0.0)
        / 100.0
        for t in panic_bottoms
    )
    early_cut_missed_dollars = sum(
        t.proceeds * (t.post_exit_20d_return_pct or 0.0) / 100.0 for t in early_cuts
    )
    good_stop_saved_dollars = sum(
        t.proceeds * abs(t.post_exit_20d_return_pct or 0.0) / 100.0 for t in good_stops
    )

    exit_section = {
        "trades_with_5d_post_exit": len(with_5d),
        "trades_with_20d_post_exit": len(with_20d),
        "avg_post_exit_5d_pct": _round_opt(float(np.mean([t.post_exit_5d_return_pct for t in with_5d])), 2) if with_5d else None,
        "avg_post_exit_20d_pct": _round_opt(float(np.mean([t.post_exit_20d_return_pct for t in with_20d])), 2) if with_20d else None,
        "winners_post_exit_5d_pct": _round_opt(float(np.mean(winner_5d)), 2) if winner_5d else None,
        "winners_post_exit_20d_pct": _round_opt(float(np.mean(winner_20d)), 2) if winner_20d else None,
        "losers_post_exit_5d_pct": _round_opt(float(np.mean(loser_5d)), 2) if loser_5d else None,
        "losers_post_exit_20d_pct": _round_opt(float(np.mean(loser_20d)), 2) if loser_20d else None,
        "panic_sold_bottoms": {
            "count": len(panic_bottoms),
            "pct_of_losers": _round_opt(len(panic_bottoms) / len(losers) * 100.0, 1) if losers else 0.0,
            "realized_loss_dollars": _round_opt(sum(t.pnl_dollars for t in panic_bottoms), 2),
            "missed_rebound_dollars": _round_opt(panic_missed_dollars, 2),
        },
        "early_winner_cuts": {
            "count": len(early_cuts),
            "pct_of_winners": _round_opt(len(early_cuts) / len(winners) * 100.0, 1) if winners else 0.0,
            "left_on_table_20d_dollars": _round_opt(early_cut_missed_dollars, 2),
        },
        "good_stops": {
            "count": len(good_stops),
            "pct_of_losers": _round_opt(len(good_stops) / len(losers) * 100.0, 1) if losers else 0.0,
            "further_loss_avoided_dollars": _round_opt(good_stop_saved_dollars, 2),
        },
    }

    buckets = {
        "chasing_green_days": chasing_section,
        "tilt_post_loss": tilt_section,
        "disposition_effect": disposition_section,
        "holding_period_edge": holding_section,
        "sizing_discipline": sizing_section,
        "exit_timing": exit_section,
    }

    # ── Ranked Top Dollar Leaks ──────────────────────────────────────────────
    leaks: List[Dict[str, Any]] = []

    def _add_leak_from_bucket(
        leak_id: str,
        title: str,
        stats: Dict[str, Any],
        actionable_rule: str,
        min_n: int = 2,
        require_worse_than_baseline: Optional[Dict[str, Any]] = None,
    ) -> None:
        n = stats.get("n") or 0
        total_pnl = stats.get("total_pnl_dollars") or 0.0
        total_alpha = stats.get("total_alpha_dollars") or 0.0
        if n < min_n:
            return
        # Must actually lose money OR significantly trail SPY
        if total_pnl >= 0 and total_alpha >= -100.0:
            return
        if require_worse_than_baseline is not None:
            b_ret = require_worse_than_baseline.get("avg_return_pct")
            s_ret = stats.get("avg_return_pct")
            if b_ret is not None and s_ret is not None and s_ret >= b_ret:
                return
        dollar_cost = round(abs(min(0.0, total_pnl)), 2)
        alpha_drag = round(abs(min(0.0, total_alpha)), 2)
        # Skip immaterial noise (<$25 realized loss AND <$50 SPY alpha drag)
        if dollar_cost < 25.0 and alpha_drag < 50.0:
            return
        primary_dollars = dollar_cost if dollar_cost >= 25.0 else alpha_drag
        wr = stats.get("win_rate_pct")
        wr_txt = f"{wr:.0f}% win rate" if wr is not None else "n/a"
        headline = (
            f"Stopping {title} would have saved ~${primary_dollars:,.0f} "
            f"({wr_txt}, n={n}, avg return {stats.get('avg_return_pct'):+.2f}%)"
            if dollar_cost >= 25.0
            else f"{title} lagged SPY by ~${alpha_drag:,.0f} ({wr_txt}, n={n})"
        )
        leaks.append({
            "leak_id": leak_id,
            "title": title,
            "dollar_cost": dollar_cost,
            "alpha_drag_dollars": alpha_drag,
            "headline": headline,
            "n": n,
            "win_rate_pct": stats.get("win_rate_pct"),
            "avg_return_pct": stats.get("avg_return_pct"),
            "avg_alpha_pct": stats.get("avg_alpha_pct"),
            "p_value": stats.get("p_value"),
            "confidence_level": stats.get("confidence_level"),
            "confidence_note": stats.get("confidence_note"),
            "actionable_rule": actionable_rule,
        })

    _add_leak_from_bucket(
        "chasing_green_days",
        "Chasing Green Days",
        chasing_section["chasing"],
        actionable_rule="Avoid buying stocks already up >4% on the day or >10% over the prior 5 sessions; wait for a pullback or halve size.",
        require_worse_than_baseline=chasing_section["non_chasing"],
    )

    _add_leak_from_bucket(
        "tilt_post_loss",
        "Tilt / Post-Loss Entries",
        tilt_section["post_loss_entries"],
        actionable_rule="Enforce a 3-trading-day cooldown (or 50% size cap) immediately after closing a losing trade.",
        require_worse_than_baseline=tilt_section["calm_entries"],
    )

    _add_leak_from_bucket(
        "oversized_trades",
        "Oversized Positions (>1.5× Median)",
        sizing_section["oversized"],
        actionable_rule=f"Cap single-trade size near your ${median_position_size:,.0f} median (<=1.5×) until edge on high-conviction bets improves.",
        require_worse_than_baseline=sizing_section["normal_sized"],
    )

    # Disposition / Bag-holding leak
    bag_stats = disposition_section["bag_held_losers"]
    if (
        (bag_stats["n"] >= 2 and (bag_stats["total_pnl_dollars"] or 0.0) < 0)
        and (has_disposition_bias or bag_hold_excess_cost > 100.0)
    ):
        bag_cost = round(abs(bag_stats["total_pnl_dollars"]), 2)
        leaks.append({
            "leak_id": "disposition_bag_holding",
            "title": "Disposition Effect / Bag-Holding Losers",
            "dollar_cost": bag_cost,
            "alpha_drag_dollars": round(abs(min(0.0, bag_stats["total_alpha_dollars"] or 0.0)), 2),
            "headline": (
                f"Bag-holding {bag_stats['n']} losers >={bag_hold_threshold_days}d cost ~${bag_cost:,.0f} "
                f"(losers held {loss_avg_hold:.1f}d vs winners {win_avg_hold:.1f}d; capping at -8% would have saved ~${bag_hold_excess_cost:,.0f})"
                if win_avg_hold is not None and loss_avg_hold is not None
                else f"Bag-holding {bag_stats['n']} losers cost ~${bag_cost:,.0f}"
            ),
            "n": bag_stats["n"],
            "win_rate_pct": bag_stats["win_rate_pct"],
            "avg_return_pct": bag_stats["avg_return_pct"],
            "avg_alpha_pct": bag_stats["avg_alpha_pct"],
            "p_value": disposition_section["hold_asymmetry_p_value"],
            "confidence_level": disposition_section["confidence_level"],
            "confidence_note": disposition_section["confidence_note"],
            "actionable_rule": "Set an explicit thesis invalidation or -8% max loss rule; stop holding losers longer than your winners.",
        })

    # Worst holding-period drag (only if negative P&L AND clearly worse than another positive bucket)
    for k, hp in holding_section.items():
        if (hp["n"] >= 3) and ((hp["total_pnl_dollars"] or 0.0) < 0):
            # Only flag if at least one other horizon has a better avg return
            other_best = max(
                (v["avg_return_pct"] for kk, v in holding_section.items() if kk != k and v["avg_return_pct"] is not None),
                default=None,
            )
            if other_best is not None and (hp["avg_return_pct"] or 0.0) < other_best:
                _add_leak_from_bucket(
                    f"holding_period_{k}",
                    f"{hp['label']} Trades",
                    hp,
                    actionable_rule=f"Reduce or eliminate {hp['label']} trades and shift capital to your higher-alpha holding window.",
                    min_n=3,
                )

    # Panic-selling bottoms leak
    if len(panic_bottoms) >= 2 and panic_missed_dollars > 100.0:
        panic_realized = abs(sum(t.pnl_dollars for t in panic_bottoms))
        conf_p, note_p = _confidence_assessment(len(panic_bottoms), None)
        leaks.append({
            "leak_id": "panic_selling_bottoms",
            "title": "Panic-Selling Local Bottoms",
            "dollar_cost": round(panic_realized, 2),
            "alpha_drag_dollars": round(panic_missed_dollars, 2),
            "headline": (
                f"{len(panic_bottoms)} losing exits rebounded >=+5% (5d) or >=+10% (20d) right after you sold "
                f"(-${panic_realized:,.0f} realized; ~${panic_missed_dollars:,.0f} rebound missed)"
            ),
            "n": len(panic_bottoms),
            "win_rate_pct": 0.0,
            "avg_return_pct": _round_opt(float(np.mean([t.return_pct for t in panic_bottoms])), 2),
            "avg_alpha_pct": _round_opt(
                float(np.mean([t.alpha_pct for t in panic_bottoms if t.alpha_pct is not None])), 2
            )
            if any(t.alpha_pct is not None for t in panic_bottoms)
            else None,
            "p_value": None,
            "confidence_level": conf_p,
            "confidence_note": note_p,
            "actionable_rule": "Before selling a sharp red move, check whether your thesis actually broke vs routine volatility.",
        })

    leaks.sort(key=lambda x: (x["dollar_cost"], x["alpha_drag_dollars"]), reverse=True)

    # ── Personal Edge Profile (Where You Actually Beat SPY) ──────────────────
    edge_strengths: List[Dict[str, Any]] = []

    # Check holding period winners
    best_hp_key = None
    best_hp_score = -1e18
    for k, hp in holding_section.items():
        if hp["n"] >= 3 and (hp["avg_alpha_pct"] is not None) and hp["avg_alpha_pct"] > 0 and (hp["total_pnl_dollars"] or 0.0) > 0:
            score = hp["total_alpha_dollars"] or 0.0
            if score > best_hp_score:
                best_hp_score = score
                best_hp_key = k

    if best_hp_key is not None:
        hp = holding_section[best_hp_key]
        edge_strengths.append({
            "edge_id": f"holding_period_{best_hp_key}",
            "title": f"{hp['label']} Holding Window",
            "headline": (
                f"{hp['label']} trades beat SPY by {hp['avg_alpha_pct']:+.2f}% avg "
                f"(+${hp['total_alpha_dollars']:,.0f} alpha, {hp['win_rate_pct']:.0f}% win rate, n={hp['n']})"
            ),
            "n": hp["n"],
            "win_rate_pct": hp["win_rate_pct"],
            "avg_return_pct": hp["avg_return_pct"],
            "avg_alpha_pct": hp["avg_alpha_pct"],
            "total_alpha_dollars": hp["total_alpha_dollars"],
            "total_pnl_dollars": hp["total_pnl_dollars"],
            "confidence_level": hp["confidence_level"],
        })

    # Check calm / non-chasing / normal-sized entries
    for eid, title, stats in [
        ("non_chasing_entries", "Disciplined Non-Chasing Entries", chasing_section["non_chasing"]),
        ("calm_entries", "Calm (Non-Tilt) Entries", tilt_section["calm_entries"]),
        ("normal_sized_entries", "Normal-Sized Positions (<=1.5× Median)", sizing_section["normal_sized"]),
    ]:
        if (
            stats["n"] >= 3
            and stats.get("avg_alpha_pct") is not None
            and stats["avg_alpha_pct"] > 0
            and (stats.get("total_pnl_dollars") or 0.0) > 0
        ):
            edge_strengths.append({
                "edge_id": eid,
                "title": title,
                "headline": (
                    f"{title}: {stats['avg_alpha_pct']:+.2f}% avg alpha vs SPY "
                    f"(+${stats['total_alpha_dollars']:,.0f} alpha, {stats['win_rate_pct']:.0f}% win rate, n={stats['n']})"
                ),
                "n": stats["n"],
                "win_rate_pct": stats["win_rate_pct"],
                "avg_return_pct": stats["avg_return_pct"],
                "avg_alpha_pct": stats["avg_alpha_pct"],
                "total_alpha_dollars": stats["total_alpha_dollars"],
                "total_pnl_dollars": stats["total_pnl_dollars"],
                "confidence_level": stats["confidence_level"],
            })

    # Per-symbol attribution (top winners & repeat losers)
    by_sym: Dict[str, List[ClosedTrade]] = defaultdict(list)
    for t in closed:
        by_sym[t.symbol].append(t)

    symbol_stats: Dict[str, Dict[str, Any]] = {}
    for sym, grp in by_sym.items():
        st = _bucket_stats(grp)
        symbol_stats[sym] = {
            "symbol": sym,
            "n": st["n"],
            "win_rate_pct": st["win_rate_pct"],
            "total_pnl_dollars": st["total_pnl_dollars"],
            "avg_return_pct": st["avg_return_pct"],
            "avg_alpha_pct": st["avg_alpha_pct"],
            "total_alpha_dollars": st["total_alpha_dollars"],
        }

    top_symbols = sorted(
        [s for s in symbol_stats.values() if (s["total_pnl_dollars"] or 0.0) > 0],
        key=lambda x: (x["total_alpha_dollars"] or 0.0, x["total_pnl_dollars"] or 0.0),
        reverse=True,
    )[:5]
    worst_symbols = sorted(
        [s for s in symbol_stats.values() if (s["total_pnl_dollars"] or 0.0) < 0],
        key=lambda x: (x["total_pnl_dollars"] or 0.0, x["total_alpha_dollars"] or 0.0),
    )[:5]

    edge_strengths.sort(key=lambda x: (x["total_alpha_dollars"] or 0.0), reverse=True)

    personal_edge = {
        "best_holding_period": best_hp_key,
        "strengths": edge_strengths,
        "top_symbols": top_symbols,
        "worst_symbols": worst_symbols,
        "symbol_stats": symbol_stats,
    }

    return buckets, leaks, personal_edge


# ── Overall Portfolio Summary ────────────────────────────────────────────────

def _build_summary(
    closed: List[ClosedTrade],
    open_positions: List[Dict[str, Any]],
    unmatched_sells: List[Dict[str, Any]],
    median_position_size: float,
    benchmark: str,
) -> Dict[str, Any]:
    n = len(closed)
    total_pnl = sum(t.pnl_dollars for t in closed)
    gross_wins = sum(t.pnl_dollars for t in closed if t.pnl_dollars > 0)
    gross_losses = abs(sum(t.pnl_dollars for t in closed if t.pnl_dollars < 0))
    profit_factor = (gross_wins / gross_losses) if gross_losses > 1e-9 else (None if gross_wins == 0 else 99.0)

    overall_stats = _bucket_stats(closed)
    unrealized_pnl = sum(p.get("unrealized_pnl_dollars") or 0.0 for p in open_positions)
    open_market_val = sum(p.get("market_value") or 0.0 for p in open_positions)

    spy_rets = [t.spy_return_pct for t in closed if t.spy_return_pct is not None]
    avg_spy_ret = float(np.mean(spy_rets)) if spy_rets else None

    date_range = (
        [min(t.entry_date for t in closed), max(t.exit_date for t in closed)]
        if closed
        else None
    )

    return {
        "closed_trade_count": n,
        "open_lot_count": len(open_positions),
        "unmatched_sell_count": len(unmatched_sells),
        "unique_symbols_closed": len({t.symbol for t in closed}),
        "date_range": date_range,
        "benchmark": benchmark,
        "total_realized_pnl_dollars": _round_opt(total_pnl, 2),
        "total_unrealized_pnl_dollars": _round_opt(unrealized_pnl, 2),
        "open_market_value_dollars": _round_opt(open_market_val, 2),
        "win_rate_pct": overall_stats["win_rate_pct"],
        "avg_return_pct": overall_stats["avg_return_pct"],
        "median_return_pct": overall_stats["median_return_pct"],
        "avg_spy_return_pct": _round_opt(avg_spy_ret, 2),
        "avg_alpha_pct": overall_stats["avg_alpha_pct"],
        "total_alpha_dollars": overall_stats["total_alpha_dollars"],
        "return_ci_95": overall_stats["return_ci_95"],
        "alpha_ci_95": overall_stats["alpha_ci_95"],
        "p_value_vs_zero": overall_stats["p_value_vs_zero"],
        "profit_factor": _round_opt(profit_factor, 2),
        "expectancy_dollars": overall_stats["avg_pnl_dollars"],
        "avg_holding_days": overall_stats["avg_holding_days"],
        "median_position_size": _round_opt(median_position_size, 2),
    }


# ── Main Engine Entry Points ─────────────────────────────────────────────────

async def run_trade_autopsy(
    raw_trades: Sequence[Dict[str, Any]],
    *,
    benchmark: str = DEFAULT_BENCHMARK,
    as_of_date: Optional[str] = None,
    cache_dir: Optional[str] = DEFAULT_CACHE_DIR,
    price_provider: Optional[Callable[[str, str, str], List[Dict[str, Any]]]] = None,
    ohlcv_map: Optional[Dict[str, OHLCVSeries]] = None,
    theses: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Run the complete 60-second trade autopsy on a unified list of trades."""
    t0 = time.perf_counter()
    normalized, skipped = normalize_trades(raw_trades)
    closed, open_lots, unmatched_sells = reconstruct_fifo_trades(normalized)

    # Determine required OHLCV date window (pad -45d for 20d RVOL/5d runup, +35d for 20d post-exit)
    all_symbols = {c.symbol for c in closed} | {o.symbol for o in open_lots}
    all_symbols.add(benchmark.upper())

    all_dates = [c.entry_ts.date() for c in closed] + [c.exit_ts.date() for c in closed] + [o.entry_ts.date() for o in open_lots]
    cap_date = date.fromisoformat(as_of_date) if as_of_date else date.today()

    fetch_stats: Dict[str, Any] = {}
    if ohlcv_map is None:
        if all_dates:
            start_d = (min(all_dates) - timedelta(days=45)).isoformat()
            end_d = min(cap_date, max(max(all_dates) + timedelta(days=35), cap_date)).isoformat()
        else:
            start_d = (cap_date - timedelta(days=60)).isoformat()
            end_d = cap_date.isoformat()
        store = MarketDataStore(cache_dir=cache_dir, price_provider=price_provider)
        ohlcv_map = await store.fetch_many(all_symbols, start_d, end_d)
        fetch_stats = store.stats

    enrich_meta = enrich_closed_trades(closed, ohlcv_map, benchmark=benchmark)
    median_size = enrich_meta["median_position_size"] or 0.0
    open_positions = mark_open_lots(open_lots, ohlcv_map, benchmark=benchmark, as_of_date=as_of_date)
    buckets, leaks, personal_edge = analyze_behavioral_buckets(closed, median_size)
    summary = _build_summary(closed, open_positions, unmatched_sells, median_size, benchmark)

    # Recent trade state (useful default context for Pre-Trade Mistake Guard)
    closed_by_exit = sorted(closed, key=lambda c: (c.exit_ts, c.trade_id))
    last_closed = closed_by_exit[-1] if closed_by_exit else None
    last_loss = next((c for c in reversed(closed_by_exit) if c.pnl_dollars < 0), None)
    recent_losing_symbols = sorted({c.symbol for c in closed_by_exit[-10:] if c.pnl_dollars < 0})

    # Optional thesis alignment coverage
    thesis_coverage = None
    if theses is not None:
        thesis_syms = {t.get("symbol", "").upper() for t in theses if t.get("why")}
        open_syms = {p["symbol"] for p in open_positions}
        traded_syms = {c.symbol for c in closed}
        thesis_coverage = {
            "theses_count": len(thesis_syms),
            "open_symbols_with_thesis": sorted(open_syms & thesis_syms),
            "open_symbols_missing_thesis": sorted(open_syms - thesis_syms),
            "closed_symbols_with_thesis_pct": _round_opt(
                len(traded_syms & thesis_syms) / len(traded_syms) * 100.0, 1
            )
            if traded_syms
            else None,
        }

    total_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    return {
        "version": "1.0",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "as_of_date": cap_date.isoformat(),
        "summary": summary,
        "top_dollar_leaks": leaks,
        "personal_edge": personal_edge,
        "behavioral_buckets": buckets,
        "recent_state": {
            "last_closed_trade_symbol": last_closed.symbol if last_closed else None,
            "last_closed_trade_date": last_closed.exit_date if last_closed else None,
            "last_closed_trade_pnl": _round_opt(last_closed.pnl_dollars, 2) if last_closed else None,
            "last_loss_symbol": last_loss.symbol if last_loss else None,
            "last_loss_date": last_loss.exit_date if last_loss else None,
            "last_loss_pnl": _round_opt(last_loss.pnl_dollars, 2) if last_loss else None,
            "recent_losing_symbols": recent_losing_symbols,
        },
        "thesis_coverage": thesis_coverage,
        "closed_trades": [c.to_dict() for c in closed],
        "open_positions": open_positions,
        "unmatched_sells": unmatched_sells,
        "diagnostics": {
            "raw_trade_count": len(raw_trades),
            "normalized_trade_count": len(normalized),
            "skipped_invalid_trades": skipped,
            "enriched_with_ohlcv": enrich_meta["enriched_with_ohlcv"],
            "market_data": fetch_stats,
            "total_elapsed_ms": total_ms,
        },
    }


def run_trade_autopsy_sync(
    raw_trades: Sequence[Dict[str, Any]], **kwargs: Any
) -> Dict[str, Any]:
    """Synchronous convenience wrapper around `run_trade_autopsy`."""
    return asyncio.run(run_trade_autopsy(raw_trades, **kwargs))


async def _load_db_transactions_for_user(user_id: str, limit: int = 500) -> List[Dict[str, Any]]:
    """Direct DB fallback for SnapTrade Transaction rows (maps into unified trade shape)."""
    from sqlalchemy import desc, select
    from core.database import get_db_session
    from models.brokerage import Transaction
    from services.recent_trades import map_snaptrade_transaction

    async with get_db_session() as db:
        rows = (
            await db.execute(
                select(Transaction)
                .where(
                    Transaction.user_id == user_id,
                    Transaction.transaction_type.in_(("BUY", "SELL")),
                )
                .order_by(desc(Transaction.transaction_date))
                .limit(limit)
            )
        ).scalars().all()

    trades: List[Dict[str, Any]] = []
    for tx in rows:
        item = map_snaptrade_transaction(tx)
        if item:
            # Preserve optional fee if stored in tx.data
            fee = _safe_float((tx.data or {}).get("fee"), 0.0)
            if fee:
                item["fee"] = abs(fee)
            trades.append(item)
    return trades


async def run_trade_autopsy_for_user(
    user_id: str,
    *,
    limit: int = 500,
    source: str = "auto",
    include_db_fallback: bool = True,
    include_theses: bool = True,
    benchmark: str = DEFAULT_BENCHMARK,
    as_of_date: Optional[str] = None,
    cache_dir: Optional[str] = DEFAULT_CACHE_DIR,
) -> Dict[str, Any]:
    """Async Finch backend entry point: pulls user trades and runs full autopsy.

    `source`:
      - "auto" (default): calls `recent_trades.get_recent_trades`, falls back to DB
        `Transaction` rows if empty/disconnected.
      - "recent_trades": strictly uses `recent_trades.get_recent_trades`.
      - "db": reads directly from the synced `Transaction` table.
    """
    from services import recent_trades

    broker = None
    trades: List[Dict[str, Any]] = []

    if source in ("auto", "recent_trades"):
        try:
            res = await recent_trades.get_recent_trades(user_id, limit=limit)
            if res.get("connected") and res.get("trades"):
                broker = res.get("broker")
                trades = res["trades"]
        except Exception as e:
            logger.warning("trade_autopsy: get_recent_trades failed for %s: %s", user_id, e)

    if (source == "db") or (not trades and source == "auto" and include_db_fallback):
        try:
            trades = await _load_db_transactions_for_user(user_id, limit=limit)
            if trades:
                broker = broker or "snaptrade_db"
        except Exception as e:
            logger.warning("trade_autopsy: DB transaction fallback failed for %s: %s", user_id, e)

    theses_list: Optional[List[Dict[str, Any]]] = None
    if include_theses:
        try:
            from services import theses as theses_svc
            theses_list = await theses_svc.list_theses(user_id)
        except Exception as e:
            logger.debug("trade_autopsy: list_theses failed (non-fatal): %s", e)

    result = await run_trade_autopsy(
        trades,
        benchmark=benchmark,
        as_of_date=as_of_date,
        cache_dir=cache_dir,
        theses=theses_list,
    )
    result["broker"] = broker
    return result


# ── Step 4: Pre-Trade Mistake Guard ──────────────────────────────────────────

def _severity_points(severity: str, confidence: str) -> int:
    base = {"high": 35, "medium": 20, "low": 10}.get(severity, 15)
    mult = {"high": 1.15, "moderate": 1.0, "low": 0.85, "insufficient": 0.6}.get(confidence, 0.85)
    return int(round(base * mult))


def evaluate_planned_trade(
    autopsy: Dict[str, Any],
    planned_trade: Dict[str, Any],
) -> Dict[str, Any]:
    """Personal Mistake Guard: score a proposed trade against THIS user's autopsy.

    Only fires warnings when the proposed trade matches a pattern that THIS user
    historically loses money or lags SPY on — avoiding generic boy-who-cried-wolf alerts.
    """
    sym = _sanitize_symbol(planned_trade.get("symbol") or "")
    side = str(planned_trade.get("side") or "BUY").strip().upper()
    amount = abs(_safe_float(planned_trade.get("amount")))
    if amount <= 0:
        qty = abs(_safe_float(planned_trade.get("quantity")))
        px = abs(_safe_float(planned_trade.get("price")))
        amount = qty * px

    day_chg = planned_trade.get("current_day_change_pct")
    rvol = planned_trade.get("rvol")
    ret_5d = planned_trade.get("recent_5d_return_pct")
    intended_hold = planned_trade.get("intended_hold_days")
    open_unreal_pct = planned_trade.get("open_unrealized_return_pct")

    recent_state = autopsy.get("recent_state") or {}
    last_pnl = planned_trade.get("last_closed_trade_pnl")
    if last_pnl is None:
        last_pnl = recent_state.get("last_closed_trade_pnl")

    days_since_loss = planned_trade.get("days_since_last_loss")
    if days_since_loss is None and recent_state.get("last_loss_date"):
        try:
            ref_d = date.fromisoformat(autopsy.get("as_of_date") or date.today().isoformat())
            loss_d = date.fromisoformat(recent_state["last_loss_date"])
            cal = max(0, (ref_d - loss_d).days)
            days_since_loss = int(round(cal * 5 / 7))
        except Exception:
            days_since_loss = None

    summary = autopsy.get("summary") or {}
    buckets = autopsy.get("behavioral_buckets") or {}
    personal_edge = autopsy.get("personal_edge") or {}
    median_size = _safe_float(summary.get("median_position_size"), 0.0)

    warnings: List[Dict[str, Any]] = []
    edge_alignments: List[Dict[str, Any]] = []
    risk_points = 0
    suggested_size: Optional[float] = None

    def _is_personal_leak(stats: Optional[Dict[str, Any]], min_n: int = 2) -> bool:
        if not stats:
            return False
        n = stats.get("n") or 0
        if n < min_n:
            return False
        pnl = stats.get("total_pnl_dollars") or 0.0
        alpha = stats.get("total_alpha_dollars") or 0.0
        avg_ret = stats.get("avg_return_pct")
        return (pnl < 0) or (alpha < -100.0 and (avg_ret is None or avg_ret < 0))

    if side == "BUY":
        # 1. Chasing Green Days check
        is_chase_today = day_chg is not None and float(day_chg) > CHASE_DAY_PCT_THRESHOLD
        is_chase_5d = ret_5d is not None and float(ret_5d) > CHASE_5D_PCT_THRESHOLD
        chasing_stats = (buckets.get("chasing_green_days") or {}).get("chasing") or {}
        non_chasing_stats = (buckets.get("chasing_green_days") or {}).get("non_chasing") or {}

        if (is_chase_today or is_chase_5d) and _is_personal_leak(chasing_stats):
            wr = chasing_stats.get("win_rate_pct")
            drag = abs(min(0.0, chasing_stats.get("total_pnl_dollars") or 0.0))
            n = chasing_stats.get("n") or 0
            conf = chasing_stats.get("confidence_level") or "low"
            high_rvol_amp = rvol is not None and float(rvol) >= HIGH_RVOL_THRESHOLD
            sev = "high" if (drag >= 500 or (wr is not None and wr <= 35) or high_rvol_amp) else "medium"
            triggers = []
            if is_chase_today:
                triggers.append(f"up {float(day_chg):+.1f}% today")
            if is_chase_5d:
                triggers.append(f"up {float(ret_5d):+.1f}% over 5d")
            if high_rvol_amp:
                triggers.append(f"{float(rvol):.1f}× RVOL")
            warnings.append({
                "leak_id": "chasing_green_days",
                "severity": sev,
                "title": "Chasing Green Days",
                "message": (
                    f"Matches your Chasing Green Days leak ({', '.join(triggers)}): "
                    f"{wr:.0f}% win rate, -${drag:,.0f} historical drag across {n} trades"
                    + (f" (vs {non_chasing_stats['win_rate_pct']:.0f}% win rate on non-chasing entries)."
                       if non_chasing_stats.get("win_rate_pct") is not None else ".")
                ),
                "historical_win_rate_pct": wr,
                "historical_dollar_drag": round(drag, 2),
                "historical_avg_alpha_pct": chasing_stats.get("avg_alpha_pct"),
                "sample_size": n,
                "confidence_level": conf,
                "suggested_adjustment": "Wait for a pullback toward prior close or cut initial size by 50%.",
            })
            risk_points += _severity_points(sev, conf)
        elif not (is_chase_today or is_chase_5d):
            if (non_chasing_stats.get("n") or 0) >= 3 and (non_chasing_stats.get("avg_alpha_pct") or 0.0) > 0:
                edge_alignments.append({
                    "edge_id": "non_chasing_entries",
                    "message": (
                        f"Non-chasing entry aligns with your edge "
                        f"({non_chasing_stats['avg_alpha_pct']:+.2f}% avg SPY alpha, "
                        f"{non_chasing_stats['win_rate_pct']:.0f}% win rate, n={non_chasing_stats['n']})."
                    ),
                })

        # 2. Tilt / Post-Loss Entry check
        on_tilt = (
            (days_since_loss is not None and int(days_since_loss) <= TILT_TRADING_DAYS_WINDOW)
            or (last_pnl is not None and float(last_pnl) < 0 and days_since_loss is None)
        )
        tilt_stats = (buckets.get("tilt_post_loss") or {}).get("post_loss_entries") or {}
        calm_stats = (buckets.get("tilt_post_loss") or {}).get("calm_entries") or {}
        tilt_over_stats = ((buckets.get("tilt_post_loss") or {}).get("sub_buckets") or {}).get("tilt_and_oversized") or {}
        is_over_now = median_size > 0 and amount > median_size * OVERSIZE_MEDIAN_MULTIPLIER

        if on_tilt and _is_personal_leak(tilt_stats):
            wr = tilt_stats.get("win_rate_pct")
            drag = abs(min(0.0, tilt_stats.get("total_pnl_dollars") or 0.0))
            n = tilt_stats.get("n") or 0
            conf = tilt_stats.get("confidence_level") or "low"
            same_sym_revenge = sym and (sym in (recent_state.get("recent_losing_symbols") or []))
            sev = "high" if (is_over_now or same_sym_revenge or drag >= 500) else "medium"
            extra = []
            if days_since_loss is not None:
                extra.append(f"{int(days_since_loss)}d after last loss")
            if last_pnl is not None and float(last_pnl) < 0:
                extra.append(f"last closed trade {float(last_pnl):+,.0f}")
            if same_sym_revenge:
                extra.append(f"re-entering recent loser {sym}")
            if is_over_now and _is_personal_leak(tilt_over_stats, min_n=1):
                extra.append("oversized while on tilt")
            warnings.append({
                "leak_id": "tilt_post_loss",
                "severity": sev,
                "title": "Post-Loss Tilt Risk",
                "message": (
                    f"Matches your Tilt / Post-Loss leak ({', '.join(extra) or 'recent realized loss'}): "
                    f"{wr:.0f}% win rate, -${drag:,.0f} historical drag across {n} post-loss trades."
                ),
                "historical_win_rate_pct": wr,
                "historical_dollar_drag": round(drag, 2),
                "historical_avg_alpha_pct": tilt_stats.get("avg_alpha_pct"),
                "sample_size": n,
                "confidence_level": conf,
                "suggested_adjustment": "Wait until 3 trading days after your last loss or cut size to 50% of median.",
            })
            risk_points += _severity_points(sev, conf)
            if median_size > 0:
                suggested_size = min(suggested_size or amount, round(median_size * 0.5, 2))
        elif not on_tilt and (calm_stats.get("n") or 0) >= 3 and (calm_stats.get("avg_alpha_pct") or 0.0) > 0:
            edge_alignments.append({
                "edge_id": "calm_entries",
                "message": (
                    f"Calm (non-tilt) entry matches your profitable regime "
                    f"({calm_stats['avg_alpha_pct']:+.2f}% avg SPY alpha, {calm_stats['win_rate_pct']:.0f}% win rate)."
                ),
            })

        # 3. Oversized Position check
        oversized_stats = (buckets.get("sizing_discipline") or {}).get("oversized") or {}
        if is_over_now and _is_personal_leak(oversized_stats):
            mult = amount / median_size
            wr = oversized_stats.get("win_rate_pct")
            drag = abs(min(0.0, oversized_stats.get("total_pnl_dollars") or 0.0))
            n = oversized_stats.get("n") or 0
            conf = oversized_stats.get("confidence_level") or "low"
            sev = "high" if (mult >= 2.0 or drag >= 1000) else "medium"
            warnings.append({
                "leak_id": "oversized_trades",
                "severity": sev,
                "title": "Oversized Bet",
                "message": (
                    f"${amount:,.0f} is {mult:.1f}× your ${median_size:,.0f} median trade size. "
                    f"Your oversized bets (>1.5×) have a {wr:.0f}% win rate and -${drag:,.0f} drag (n={n})."
                ),
                "historical_win_rate_pct": wr,
                "historical_dollar_drag": round(drag, 2),
                "historical_avg_alpha_pct": oversized_stats.get("avg_alpha_pct"),
                "sample_size": n,
                "confidence_level": conf,
                "suggested_adjustment": f"Size down to ~${median_size:,.0f} (1.0× median).",
            })
            risk_points += _severity_points(sev, conf)
            suggested_size = min(suggested_size or amount, round(median_size, 2))

        # 4. Intended Holding Period check
        if intended_hold is not None:
            hb = _holding_bucket(int(intended_hold))
            hp_stats = (buckets.get("holding_period_edge") or {}).get(hb) or {}
            if _is_personal_leak(hp_stats, min_n=3):
                wr = hp_stats.get("win_rate_pct")
                drag = abs(min(0.0, hp_stats.get("total_pnl_dollars") or 0.0))
                conf = hp_stats.get("confidence_level") or "low"
                sev = "medium"
                warnings.append({
                    "leak_id": f"holding_period_{hb}",
                    "severity": sev,
                    "title": f"Weak Holding Horizon ({hp_stats.get('label', hb)})",
                    "message": (
                        f"Your {hp_stats.get('label', hb)} trades average {hp_stats.get('avg_alpha_pct'):+.2f}% alpha vs SPY "
                        f"({wr:.0f}% win rate, -${drag:,.0f} drag, n={hp_stats['n']})."
                    ),
                    "historical_win_rate_pct": wr,
                    "historical_dollar_drag": round(drag, 2),
                    "historical_avg_alpha_pct": hp_stats.get("avg_alpha_pct"),
                    "sample_size": hp_stats["n"],
                    "confidence_level": conf,
                    "suggested_adjustment": "Reconsider timeframe or confirm catalyst fits your profitable holding window.",
                })
                risk_points += _severity_points(sev, conf)
            elif (hp_stats.get("n") or 0) >= 3 and (hp_stats.get("avg_alpha_pct") or 0.0) > 0:
                edge_alignments.append({
                    "edge_id": f"holding_period_{hb}",
                    "message": (
                        f"Intended hold ({int(intended_hold)}d) sits inside your strongest window "
                        f"({hp_stats.get('label', hb)}: {hp_stats['avg_alpha_pct']:+.2f}% avg SPY alpha)."
                    ),
                })

        # 5. Repeat Loser Ticker check
        sym_stats = (personal_edge.get("symbol_stats") or {}).get(sym)
        if sym_stats and (sym_stats.get("n") or 0) >= 3 and (sym_stats.get("total_pnl_dollars") or 0.0) < 0 and (sym_stats.get("win_rate_pct") or 100) <= 40:
            drag = abs(sym_stats["total_pnl_dollars"])
            sev = "medium" if drag >= 300 else "low"
            warnings.append({
                "leak_id": f"repeat_loser_symbol_{sym}",
                "severity": sev,
                "title": f"Repeat Loser Ticker ({sym})",
                "message": (
                    f"You are {sym_stats['win_rate_pct']:.0f}% win rate on {sym} across {sym_stats['n']} past trades "
                    f"(-${drag:,.0f} total P&L)."
                ),
                "historical_win_rate_pct": sym_stats["win_rate_pct"],
                "historical_dollar_drag": round(drag, 2),
                "historical_avg_alpha_pct": sym_stats.get("avg_alpha_pct"),
                "sample_size": sym_stats["n"],
                "confidence_level": "moderate" if sym_stats["n"] >= 5 else "low",
                "suggested_adjustment": f"Write an explicit thesis & invalidation level before re-entering {sym}.",
            })
            risk_points += _severity_points(sev, "moderate" if sym_stats["n"] >= 5 else "low")

    else:  # SELL side checks (panic selling bottoms / cutting winners early)
        exit_b = buckets.get("exit_timing") or {}
        disp_b = buckets.get("disposition_effect") or {}
        panic_info = exit_b.get("panic_sold_bottoms") or {}
        early_info = exit_b.get("early_winner_cuts") or {}

        if (
            (open_unreal_pct is not None and float(open_unreal_pct) < -3.0)
            and (day_chg is not None and float(day_chg) <= -3.0)
            and (panic_info.get("count") or 0) >= 2
        ):
            warnings.append({
                "leak_id": "panic_selling_bottoms",
                "severity": "medium",
                "title": "Potential Panic-Sell on Red Day",
                "message": (
                    f"Selling {sym} down {float(day_chg):.1f}% today at an unrealized loss ({float(open_unreal_pct):+.1f}%). "
                    f"Historically {panic_info['count']} of your losing exits rebounded quickly "
                    f"(~${panic_info.get('missed_rebound_dollars', 0):,.0f} rebound missed)."
                ),
                "historical_win_rate_pct": 0.0,
                "historical_dollar_drag": panic_info.get("missed_rebound_dollars", 0.0),
                "historical_avg_alpha_pct": None,
                "sample_size": panic_info["count"],
                "confidence_level": "moderate" if panic_info["count"] >= 5 else "low",
                "suggested_adjustment": "Confirm thesis invalidation rather than reacting to intraday volatility.",
            })
            risk_points += 20

        if (
            (open_unreal_pct is not None and 0 < float(open_unreal_pct) <= 8.0)
            and disp_b.get("has_disposition_bias")
            and (early_info.get("count") or 0) >= 2
        ):
            warnings.append({
                "leak_id": "early_winner_cut",
                "severity": "low",
                "title": "Early Winner-Cutting Habit",
                "message": (
                    f"Taking a small +{float(open_unreal_pct):.1f}% gain on {sym}. You historically cut winners "
                    f"much faster than losers ({disp_b.get('winner_avg_hold_days')}d vs {disp_b.get('loser_avg_hold_days')}d), "
                    f"leaving ~${early_info.get('left_on_table_20d_dollars', 0):,.0f} on the table across {early_info['count']} early exits."
                ),
                "historical_win_rate_pct": None,
                "historical_dollar_drag": early_info.get("left_on_table_20d_dollars", 0.0),
                "historical_avg_alpha_pct": None,
                "sample_size": early_info["count"],
                "confidence_level": disp_b.get("confidence_level", "low"),
                "suggested_adjustment": "Consider trimming half and trailing a stop instead of exiting 100% early.",
            })
            risk_points += 12

    # Clamp risk_score 0..100 and ensure any active warning elevates verdict above "clear"
    if warnings and risk_points < 25:
        risk_points = 25
    risk_score = max(0, min(100, risk_points))
    if risk_score >= 80:
        verdict = "block_recommended"
    elif risk_score >= 55:
        verdict = "high_risk"
    elif risk_score >= 25:
        verdict = "caution"
    else:
        verdict = "clear"

    if not warnings:
        if edge_alignments:
            summary_txt = f"CLEAR ({risk_score}/100): No personal behavioral leaks triggered for {side} {sym}; aligns with your profitable edge."
        else:
            summary_txt = f"CLEAR ({risk_score}/100): No personal mistake patterns matched for {side} {sym}."
    else:
        top_titles = ", ".join(w["title"] for w in warnings[:2])
        summary_txt = (
            f"{verdict.upper().replace('_', ' ')} ({risk_score}/100): "
            f"{side} {sym} matches {len(warnings)} personal leak(s) — {top_titles}."
        )

    return {
        "symbol": sym,
        "side": side,
        "amount": _round_opt(amount, 2),
        "risk_score": risk_score,
        "verdict": verdict,
        "warnings": warnings,
        "edge_alignments": edge_alignments,
        "suggested_position_size": suggested_size,
        "summary": summary_txt,
    }


# ── Markdown Report Renderer (for Finch Chat / Digest / UI) ──────────────────

def render_autopsy_markdown(autopsy: Dict[str, Any], title: str = "60-Second Brokerage Trade Autopsy") -> str:
    """Render a crisp, scannable Markdown summary of an autopsy result."""
    s = autopsy.get("summary") or {}
    leaks = autopsy.get("top_dollar_leaks") or []
    edge = autopsy.get("personal_edge") or {}
    buckets = autopsy.get("behavioral_buckets") or {}
    diag = autopsy.get("diagnostics") or {}

    lines = [
        f"# {title}",
        "",
        f"- **Closed Round-Trips:** {s.get('closed_trade_count', 0)} "
        f"(Open lots: {s.get('open_lot_count', 0)}, Unmatched pre-window sells: {s.get('unmatched_sell_count', 0)})",
        f"- **Realized P&L:** ${s.get('total_realized_pnl_dollars', 0):+,.2f} "
        f"| **Win Rate:** {s.get('win_rate_pct')}% "
        f"| **Profit Factor:** {s.get('profit_factor')}",
        f"- **Benchmark ({s.get('benchmark', 'SPY')}) Alpha:** "
        f"{s.get('avg_alpha_pct')}% avg/trade (${s.get('total_alpha_dollars', 0):+,.2f} total $ alpha)",
        f"- **Avg Hold:** {s.get('avg_holding_days')}d | **Median Size:** ${s.get('median_position_size') or 0:,.2f}",
        "",
        "## Top Dollar Leaks",
    ]

    if not leaks:
        lines.append("- No statistically negative behavioral leaks detected in this sample.")
    else:
        for idx, lk in enumerate(leaks[:5], 1):
            lines.append(
                f"{idx}. **{lk['title']}** — {lk['headline']} "
                f"_(confidence: {lk['confidence_level']})_"
            )
            lines.append(f"   - Rule: {lk['actionable_rule']}")

    lines.extend(["", "## Personal Edge Profile (Where You Beat SPY)"])
    strengths = edge.get("strengths") or []
    if not strengths:
        lines.append("- No positive SPY-beating behavioral bucket found yet.")
    else:
        for st in strengths[:4]:
            lines.append(f"- **{st['title']}** — {st['headline']}")

    hp = buckets.get("holding_period_edge") or {}
    lines.extend([
        "",
        "## Holding-Period Breakdown",
        "| Horizon | Trades (n) | Win Rate | Avg Return | Avg SPY Alpha | Total P&L | Total Alpha $ |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ])
    for key in ("intraday_short", "swing_4_15d", "position_15d_plus"):
        b = hp.get(key) or {}
        if not b.get("n"):
            continue
        avg_a = b.get("avg_alpha_pct")
        alpha_str = f"{avg_a:+.2f}%" if avg_a is not None else "n/a"
        avg_r = b.get("avg_return_pct")
        ret_str = f"{avg_r:+.2f}%" if avg_r is not None else "n/a"
        lines.append(
            f"| {b.get('label', key)} | {b['n']} | {b.get('win_rate_pct')}% | "
            f"{ret_str} | {alpha_str} | "
            f"${b.get('total_pnl_dollars', 0):+,.2f} | ${b.get('total_alpha_dollars', 0):+,.2f} |"
        )

    lines.extend([
        "",
        f"_Computed in {diag.get('total_elapsed_ms', 0)} ms "
        f"(OHLCV loaded: {diag.get('market_data', {}).get('symbols_loaded', 'n/a')} symbols)._",
    ])
    return "\n".join(lines) + "\n"
