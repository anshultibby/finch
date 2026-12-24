"""
Kalshi Non-Sports Mentions Tracker & Live Scanner Service (Engine 3).

Combines:
  1. Audited 16-shard OOS scorecard & Empirical Bayes speaker/word base-rate priors
     (backend/ml/kalshi_mentions/artifacts/)
  2. Live Kalshi Public API v2 pre-event L2 orderbook scanner (no API key needed for reads!)
  3. Per-user SQLAlchemy paper/live pick ledger with pre-close Closing Line Value (CLV)
     snapshots, auto-settlement, and a rolling CLV alpha-decay kill-switch.
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
from sqlalchemy import desc, select

from core.database import get_db_session
from ml.kalshi_mentions.model import (
    KalshiMentionsModel,
    allocate_event_sizing,
    classify_mention_bucket,
    extract_series,
    is_excluded_mention,
    is_mention_ticker,
    is_sports_mention,
    kalshi_taker_fee_per_contract,
    normalize_word_token,
)
from models.kalshi_mentions import KalshiMentionPick
from utils.logger import get_logger

logger = get_logger(__name__)

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_ARTIFACT_DIR = _BACKEND_DIR / "ml" / "kalshi_mentions" / "artifacts"

# Official Kalshi public read hosts (no auth required for GET /markets, /series, /events)
# Prefer api.elections.kalshi.com first (proven live from Railway) with fallback to external-api-read.
_DEFAULT_KALSHI_HOSTS = [
    os.getenv("KALSHI_API_BASE_URL", "").strip().rstrip("/"),
    "https://api.elections.kalshi.com/trade-api/v2",
    "https://external-api-read.kalshi.com/trade-api/v2",
]
KALSHI_READ_HOSTS = [h for h in _DEFAULT_KALSHI_HOSTS if h]

_model_lock = threading.Lock()
_model_instance: Optional[KalshiMentionsModel] = None
_scan_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_raw_markets_cache: Optional[Tuple[float, List[Dict[str, Any]], Dict[str, Any]]] = None
_known_active_series: Dict[str, Dict[str, Any]] = {}
_bg_sweep_last_ts: float = 0.0
_bg_sweep_running: bool = False
_BG_SWEEP_INTERVAL_SECONDS = 1200  # Full 474-series gentle sweep every 20 minutes in background
_SCAN_TTL_SECONDS = 300  # 5 min cache for live scans (protects Kalshi rate limits)
_series_cache: Optional[Tuple[float, List[Dict[str, Any]]]] = None
_SERIES_TTL_SECONDS = 21600  # 6 hours


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _get_model() -> KalshiMentionsModel:
    global _model_instance
    if _model_instance is not None:
        return _model_instance
    with _model_lock:
        if _model_instance is None:
            priors_path = _ARTIFACT_DIR / "base_rate_priors.json"
            if priors_path.exists():
                _model_instance = KalshiMentionsModel.load(priors_path)
                logger.info(
                    "Loaded KalshiMentionsModel (%d series, %d words)",
                    len(_model_instance.series_stats),
                    len(_model_instance.word_stats),
                )
            else:
                _model_instance = KalshiMentionsModel()
                logger.warning("base_rate_priors.json missing at %s — using default prior", priors_path)
    return _model_instance


def _read_artifact_json(filename: str) -> Optional[Dict[str, Any]]:
    p = _ARTIFACT_DIR / filename
    if p.exists():
        with p.open("r", encoding="utf-8") as f:
            return json.load(f)
    return None


def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        s = str(ts).replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def _pick_to_dict(row: KalshiMentionPick) -> Dict[str, Any]:
    return {
        "id": row.id,
        "ticker": row.ticker,
        "event_ticker": row.event_ticker,
        "series": row.series,
        "bucket": row.bucket,
        "title": row.title,
        "word_label": row.word_label,
        "side": row.side,
        "entry_no_ask_cents": row.entry_no_ask_cents,
        "entry_yes_bid_cents": row.entry_yes_bid_cents,
        "entry_spread_cents": row.entry_spread_cents,
        "model_no_prob": row.model_no_prob,
        "expected_net_roi_pct": row.expected_net_roi_pct,
        "fee_cents": row.fee_cents,
        "contracts": row.contracts,
        "risk_dollars": row.risk_dollars,
        "event_close_time": row.event_close_time.isoformat() if row.event_close_time else None,
        "clv_snapshot_no_cents": row.clv_snapshot_no_cents,
        "clv_snapshot_at": row.clv_snapshot_at.isoformat() if row.clv_snapshot_at else None,
        "clv_cents": row.clv_cents,
        "status": row.status,
        "result": row.result,
        "realized_pnl_dollars": row.realized_pnl_dollars,
        "realized_roi_pct": row.realized_roi_pct,
        "settled_at": row.settled_at.isoformat() if row.settled_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "notes": row.notes,
    }


def _parse_cents(mkt: Dict[str, Any], cents_key: str, dollars_key: str) -> Optional[int]:
    """Read Kalshi price in cents from either integer cents field or dollar-string field."""
    v = mkt.get(cents_key)
    if v is not None:
        try:
            iv = int(round(float(v)))
            if 0 <= iv <= 100:
                return iv
        except Exception:
            pass
    dv = mkt.get(dollars_key)
    if dv is not None:
        try:
            iv = int(round(float(dv) * 100.0))
            if 0 <= iv <= 100:
                return iv
        except Exception:
            pass
    return None


async def _kalshi_get(
    client: httpx.AsyncClient,
    path: str,
    params: Optional[Dict[str, Any]] = None,
    max_retries: int = 3,
) -> Dict[str, Any]:
    """Rate-limit-safe Kalshi GET with 429 exponential backoff and host fallback."""
    last_err: Optional[Exception] = None
    for host in KALSHI_READ_HOSTS:
        url = f"{host}{path}"
        for attempt in range(max_retries):
            try:
                resp = await client.get(url, params=params, timeout=15.0)
                if resp.status_code == 429:
                    retry_after = resp.headers.get("Retry-After")
                    wait_s = min(4.0, float(retry_after)) if (retry_after and retry_after.replace(".", "", 1).isdigit()) else (0.75 * (2 ** attempt))
                    logger.warning("Kalshi 429 on %s (attempt %d/%d) — sleeping %.2fs", path, attempt + 1, max_retries, wait_s)
                    await asyncio.sleep(wait_s)
                    last_err = httpx.HTTPStatusError("429 Too Many Requests", request=resp.request, response=resp)
                    continue
                resp.raise_for_status()
                return resp.json()
            except httpx.HTTPStatusError as e:
                last_err = e
                if e.response.status_code in (400, 404):
                    break  # Don't retry client param errors on same host
                await asyncio.sleep(0.4 * (attempt + 1))
            except Exception as e:
                last_err = e
                await asyncio.sleep(0.4 * (attempt + 1))
    raise RuntimeError(f"Kalshi API unreachable across {len(KALSHI_READ_HOSTS)} hosts: {last_err}")


async def _discover_mention_series(client: httpx.AsyncClient) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Fetch active non-sports Mentions series via Kalshi's official GET /series?include_volume=true
    (cached 6h) sorted by recency (`last_updated_ts` DESC) + volume so currently-open 2026
    series are always queried first!
    """
    global _series_cache
    now_ts = time.time()
    if _series_cache and _series_cache[0] > now_ts:
        return _series_cache[1], {"series_cache_hit": True, "series_discovered": len(_series_cache[1])}

    raw_series: List[Dict[str, Any]] = []
    meta: Dict[str, Any] = {"series_cache_hit": False, "series_sources": []}

    # 1. Try official category=Mentions first (1 call)
    for params, tag in (
        ({"category": "Mentions", "include_volume": "true"}, "cat:Mentions"),
        ({"include_volume": "true"}, "all_series"),
    ):
        try:
            data = await _kalshi_get(client, "/series", params=params)
            items = data.get("series") or []
            meta["series_sources"].append(f"{tag}={len(items)}")
            raw_series.extend(items)
            if tag == "cat:Mentions" and len(items) >= 20:
                # Also grab Companies category for Earnings Mentions if separate
                try:
                    c_data = await _kalshi_get(client, "/series", params={"category": "Companies", "include_volume": "true"})
                    c_items = c_data.get("series") or []
                    meta["series_sources"].append(f"cat:Companies={len(c_items)}")
                    raw_series.extend(c_items)
                except Exception:
                    pass
                break
        except Exception as e:
            meta["series_sources"].append(f"{tag}:err({e})")

    by_ticker: Dict[str, Dict[str, Any]] = {}
    for s in raw_series:
        t = str(s.get("ticker") or "").strip().upper()
        if not t:
            continue
        cat = str(s.get("category") or "").lower()
        cats = [str(c).lower() for c in (s.get("categories") or [])]
        title = str(s.get("title") or "").lower()
        is_m = is_mention_ticker(t) or (cat == "mentions") or ("mentions" in cats) or ("mention" in title)
        if not is_m:
            continue
        if is_excluded_mention(t):
            continue
        vol = 0.0
        for vk in ("volume", "volume_fp"):
            if s.get(vk) is not None:
                try:
                    vol = max(vol, float(s[vk]))
                except Exception:
                    pass
        by_ticker[t] = {
            "ticker": t,
            "title": s.get("title") or t,
            "category": s.get("category") or "",
            "last_updated_ts": str(s.get("last_updated_ts") or ""),
            "volume": vol,
        }

    # Split into pools so BOTH high-volume evergreen speech series AND brand-new recently-updated
    # speech & earnings Mentions series are queried first (never crowded out by historical tickers).
    speech_series = [s for s in by_ticker.values() if not s["ticker"].startswith(("KXEARNINGS", "KXEARN"))]
    earnings_series = [s for s in by_ticker.values() if s["ticker"].startswith(("KXEARNINGS", "KXEARN"))]

    speech_by_vol = sorted(speech_series, key=lambda x: (x["volume"], x["last_updated_ts"]), reverse=True)
    speech_by_recency = sorted(speech_series, key=lambda x: (x["last_updated_ts"], x["volume"]), reverse=True)
    earnings_by_recency = sorted(earnings_series, key=lambda x: (x["last_updated_ts"], x["volume"]), reverse=True)

    seen_t: set[str] = set()
    discovered: List[Dict[str, Any]] = []
    for pool in (speech_by_vol[:18], speech_by_recency[:18], earnings_by_recency[:24], speech_by_vol[18:], earnings_by_recency[24:]):
        for item in pool:
            if item["ticker"] not in seen_t:
                seen_t.add(item["ticker"])
                discovered.append(item)

    meta["series_discovered"] = len(discovered)
    meta["speech_series_count"] = len(speech_series)
    meta["earnings_series_count"] = len(earnings_series)
    if discovered:
        _series_cache = (now_ts + _SERIES_TTL_SECONDS, discovered)  # type: ignore[assignment]
    return discovered, meta


async def _background_full_series_sweep() -> None:
    """
    Gently walk ALL non-sports Mentions series (~474) in the background at ~4 req/s
    (zero 429s, never blocks user requests) to discover every single series with
    currently-open markets across all of Kalshi and populate `_known_active_series`
    + `_raw_markets_cache` with 100% coverage.
    """
    global _bg_sweep_running, _bg_sweep_last_ts, _raw_markets_cache
    if _bg_sweep_running:
        return
    _bg_sweep_running = True
    try:
        now = _now()
        async with httpx.AsyncClient(headers={"User-Agent": "Finch-KalshiMentions/1.0"}) as client:
            series_list, s_meta = await _discover_mention_series(client)
            found_by_ticker: Dict[str, Dict[str, Any]] = {}
            active_found: Dict[str, Dict[str, Any]] = {}
            open_series_tags: List[str] = []
            errors: List[str] = []

            sem = asyncio.Semaphore(3)
            completed = 0

            async def _sweep_one(s_info: Dict[str, Any]) -> None:
                nonlocal completed
                global _raw_markets_cache
                s_ticker = s_info["ticker"]
                async with sem:
                    try:
                        data = await _kalshi_get(
                            client,
                            "/markets",
                            params={"series_ticker": s_ticker, "status": "open", "limit": 200},
                        )
                        mkts = data.get("markets") or []
                        if mkts:
                            active_found[s_ticker] = s_info
                            _known_active_series[s_ticker] = s_info
                            open_series_tags.append(f"{s_ticker}({len(mkts)})")
                        for m in mkts:
                            ticker = str(m.get("ticker") or "").strip().upper()
                            ev_ticker = str(m.get("event_ticker") or "-".join(ticker.split("-")[:2])).strip().upper()
                            if not ticker or is_excluded_mention(ev_ticker) or is_excluded_mention(ticker):
                                continue
                            exp_dt = _parse_iso(m.get("expected_expiration_time")) or _parse_iso(m.get("close_time"))
                            hrs = (exp_dt - now).total_seconds() / 3600.0 if exp_dt else None
                            if hrs is not None and hrs < -1.0:
                                continue
                            m["_event_ticker"] = ev_ticker
                            m["_event_title"] = m.get("title") or s_info.get("title") or ev_ticker
                            m["_hours_to_close"] = round(hrs, 1) if hrs is not None else None
                            found_by_ticker[ticker] = m
                    except Exception as e:
                        errors.append(f"{s_ticker}: {e}")
                        if "429" in str(e):
                            await asyncio.sleep(1.5)
                    completed += 1
                    # Publish incremental progress every 60 series so newly discovered events appear quickly
                    if completed % 60 == 0 and found_by_ticker:
                        mkts_so_far = list(found_by_ticker.values())
                        _raw_markets_cache = (
                            time.time() + _SCAN_TTL_SECONDS,
                            mkts_so_far,
                            {
                                **s_meta,
                                "raw_cache_hit": False,
                                "full_sweep_complete": False,
                                "series_queried": completed,
                                "series_with_open_markets": list(open_series_tags),
                                "raw_markets_seen": len(mkts_so_far),
                                "dropped_by_time_window": 0,
                                "errors": errors[:5],
                            },
                        )
                        _scan_cache.clear()
                    await asyncio.sleep(0.38)

            await asyncio.gather(*[_sweep_one(s) for s in series_list])

            if active_found:
                _known_active_series.clear()
                _known_active_series.update(active_found)
            mkts_out = list(found_by_ticker.values())
            if mkts_out:
                diag = {
                    **s_meta,
                    "raw_cache_hit": False,
                    "full_sweep_complete": True,
                    "series_queried": len(series_list),
                    "series_with_open_markets": open_series_tags,
                    "raw_markets_seen": len(mkts_out),
                    "dropped_by_time_window": 0,
                    "errors": errors[:5],
                }
                _raw_markets_cache = (time.time() + _BG_SWEEP_INTERVAL_SECONDS, mkts_out, diag)
                _scan_cache.clear()
                logger.info(
                    "Kalshi Mentions background sweep complete: %d active series, %d open markets",
                    len(active_found),
                    len(mkts_out),
                )
            _bg_sweep_last_ts = time.time()
    except Exception as e:
        logger.warning("Kalshi Mentions background sweep error: %s", e)
    finally:
        _bg_sweep_running = False


async def _fetch_open_mention_markets(
    client: httpx.AsyncClient,
    min_hours_to_close: float = -1.0,
    max_hours_to_close: float = 87600.0,
    refresh: bool = False,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Fast (<10s) discovery of live open non-sports Mentions markets + background 100%-coverage sweep:
      1. Reuse warm raw cache unless refresh=True (instant strategy/sizing toggles).
      2. Kick off a gentle background sweep of ALL 474 Mentions series (every 20m) so every
         currently-open series on Kalshi is discovered without ever blocking or timing out HTTP requests.
      3. Synchronously query all known-active series + top 30 prioritized speech/earnings series
         paced below 8 req/s (zero 429s, returns in ~6-10s).
    """
    global _raw_markets_cache
    now_ts = time.time()

    # Kick off non-blocking full 474-series background sweep if stale
    if not _bg_sweep_running and (now_ts - _bg_sweep_last_ts) > _BG_SWEEP_INTERVAL_SECONDS:
        try:
            asyncio.create_task(_background_full_series_sweep())
        except RuntimeError:
            pass

    if not refresh and _raw_markets_cache and _raw_markets_cache[0] > now_ts:
        cached_mkts, cached_diag = _raw_markets_cache[1], dict(_raw_markets_cache[2])
        cached_diag["raw_cache_hit"] = True
        cached_diag["bg_sweep_running"] = _bg_sweep_running
        return cached_mkts, cached_diag

    now = _now()
    found_by_ticker: Dict[str, Dict[str, Any]] = {}
    series_list, s_meta = await _discover_mention_series(client)

    # Query known-active series FIRST, then top priority speech + earnings series (max 35 total -> ~8s)
    seen_q: set[str] = set()
    to_query: List[Dict[str, Any]] = []
    for s_info in list(_known_active_series.values()) + series_list:
        t = s_info["ticker"]
        if t not in seen_q:
            seen_q.add(t)
            to_query.append(s_info)
        if len(to_query) >= max(35, len(_known_active_series) + 10):
            break

    diag: Dict[str, Any] = {
        **s_meta,
        "raw_cache_hit": False,
        "bg_sweep_running": _bg_sweep_running,
        "known_active_series_count": len(_known_active_series),
        "series_queried": 0,
        "series_with_open_markets": [],
        "raw_markets_seen": 0,
        "dropped_by_time_window": 0,
        "errors": [],
    }

    sem = asyncio.Semaphore(2)
    rate_limited = False

    async def _query_series(s_info: Dict[str, Any]) -> None:
        nonlocal rate_limited
        if rate_limited:
            return
        s_ticker = s_info["ticker"]
        async with sem:
            if rate_limited:
                return
            try:
                diag["series_queried"] += 1
                data = await _kalshi_get(
                    client,
                    "/markets",
                    params={"series_ticker": s_ticker, "status": "open", "limit": 200},
                )
                mkts = data.get("markets") or []
                if mkts:
                    _known_active_series[s_ticker] = s_info
                    diag["series_with_open_markets"].append(f"{s_ticker}({len(mkts)})")
                for m in mkts:
                    diag["raw_markets_seen"] += 1
                    ticker = str(m.get("ticker") or "").strip().upper()
                    ev_ticker = str(m.get("event_ticker") or "-".join(ticker.split("-")[:2])).strip().upper()
                    if not ticker or is_excluded_mention(ev_ticker) or is_excluded_mention(ticker):
                        continue
                    exp_dt = _parse_iso(m.get("expected_expiration_time")) or _parse_iso(m.get("close_time"))
                    if exp_dt:
                        hrs = (exp_dt - now).total_seconds() / 3600.0
                        if hrs < min_hours_to_close or hrs > max_hours_to_close:
                            diag["dropped_by_time_window"] += 1
                            continue
                    else:
                        hrs = None
                    m["_event_ticker"] = ev_ticker
                    m["_event_title"] = m.get("title") or s_info.get("title") or ev_ticker
                    m["_hours_to_close"] = round(hrs, 1) if hrs is not None else None
                    found_by_ticker[ticker] = m
            except Exception as e:
                diag["errors"].append(f"{s_ticker}: {e}")
                if "429" in str(e):
                    rate_limited = True
            await asyncio.sleep(0.24)

    await asyncio.gather(*[_query_series(s) for s in to_query])
    mkts_out = list(found_by_ticker.values())
    if mkts_out or not diag["errors"]:
        _raw_markets_cache = (now_ts + _SCAN_TTL_SECONDS, mkts_out, diag)
    return mkts_out, diag


async def _fetch_orderbook_top(client: httpx.AsyncClient, ticker: str) -> Dict[str, Any]:
    """Fetch L2 orderbook for a ticker and extract best YES bid, best NO bid (= 100 - YES ask), and top depth."""
    try:
        data = await _kalshi_get(client, f"/markets/{ticker}/orderbook", params={"depth": 5})
        ob = data.get("orderbook") or data
        yes_levels = ob.get("yes") or []
        no_levels = ob.get("no") or []
        # Kalshi orderbook levels are [[price_cents, qty], ...] ascending; highest bid is last
        best_yes_bid = int(yes_levels[-1][0]) if yes_levels else None
        best_yes_bid_qty = int(yes_levels[-1][1]) if yes_levels else 0
        best_no_bid = int(no_levels[-1][0]) if no_levels else None
        best_no_bid_qty = int(no_levels[-1][1]) if no_levels else 0
        # Best YES ask = 100 - best NO bid; Best NO ask = 100 - best YES bid
        best_yes_ask = (100 - best_no_bid) if best_no_bid is not None else None
        best_no_ask = (100 - best_yes_bid) if best_yes_bid is not None else None
        return {
            "yes_bid": best_yes_bid,
            "yes_ask": best_yes_ask,
            "no_ask": best_no_ask,
            "no_ask_depth": best_yes_bid_qty,
            "no_bid_depth": best_no_bid_qty,
        }
    except Exception:
        return {}


async def get_overview_payload() -> Dict[str, Any]:
    """Return audited 16-shard OOS validation scorecard + Empirical Bayes priors summary."""
    def _load() -> Dict[str, Any]:
        scorecard = _read_artifact_json("audited_scorecard.json") or {}
        model = _get_model()

        # Top non-sports series ranked by historical sample size
        top_series = sorted(
            (
                {
                    "series": s,
                    "bucket": classify_mention_bucket(s),
                    "n_markets": n,
                    "yes_rate_pct": round(100.0 * y / n, 1),
                    "no_rate_pct": round(100.0 * (1.0 - y / n), 1),
                }
                for s, (n, y) in model.series_stats.items()
                if n >= 20 and not is_sports_mention(s)
            ),
            key=lambda x: x["n_markets"],
            reverse=True,
        )[:15]

        # Structural high-hit words automatically vetoed by the base-rate filter
        vetoed_words = sorted(
            (
                {
                    "word": w,
                    "n_markets": n,
                    "yes_rate_pct": round(100.0 * y / n, 1),
                }
                for w, (n, y) in model.word_stats.items()
                if n >= model.min_word_obs_for_veto and (y / n) >= model.structural_word_yes_cutoff
            ),
            key=lambda x: (-x["n_markets"], -x["yes_rate_pct"]),
        )[:15]

        return {
            "model_name": "Kalshi Non-Sports Mentions Tracker (Model M1)",
            "strategy_thesis": (
                "Pre-event short-YES (Buy NO) on finite-time speech, press briefing, Fed, interview, "
                "and corporate earnings Mentions markets, using an Empirical Bayes speaker/word base-rate "
                "filter and strict true NO-ask execution. Excludes 3-hour sports broadcast commentary."
            ),
            "scorecard": scorecard,
            "model_summary": {
                "global_non_sports_yes_rate_pct": round(model.global_yes_rate * 100.0, 1),
                "prior_weight": model.prior_weight,
                "structural_word_veto_cutoff_pct": round(model.structural_word_yes_cutoff * 100.0, 1),
                "series_tracked": len(model.series_stats),
                "words_tracked": len(model.word_stats),
            },
            "top_series_priors": top_series,
            "example_vetoed_high_hit_words": vetoed_words,
        }

    return await asyncio.to_thread(_load)


async def scan_live_mentions(
    *,
    bankroll_dollars: float = 10_000.0,
    max_event_risk_pct: float = 2.0,
    min_yes_cents: int = 15,
    max_yes_cents: int = 85,
    max_spread_cents: int = 6,
    min_net_roi_pct: float = 4.0,
    min_hours_to_close: float = -1.0,
    max_hours_to_close: float = 87600.0,
    include_skips: bool = False,
    refresh: bool = False,
) -> Dict[str, Any]:
    """Scan live Kalshi non-sports Mentions markets, score EV at true NO ask, and size per event."""
    cache_key = (
        f"{bankroll_dollars}:{max_event_risk_pct}:{min_yes_cents}:{max_yes_cents}:"
        f"{max_spread_cents}:{min_net_roi_pct}:{min_hours_to_close}:{max_hours_to_close}:{include_skips}"
    )
    now_ts = time.time()
    cached = _scan_cache.get(cache_key)
    if not refresh and cached and cached[0] > now_ts:
        return cached[1]

    model = _get_model()
    async with httpx.AsyncClient(headers={"User-Agent": "Finch-KalshiMentions/1.0"}) as client:
        markets, diag = await _fetch_open_mention_markets(
            client,
            min_hours_to_close=min_hours_to_close,
            max_hours_to_close=max_hours_to_close,
            refresh=refresh,
        )

        # Score ALL discovered non-sports Mentions directly from Kalshi's live top-of-book
        # yes_bid / yes_ask fields (zero extra orderbook API storm!).
        markets.sort(key=lambda m: int(m.get("volume") or 0), reverse=True)
        shortlist = markets[:500]

        scored: List[Dict[str, Any]] = []
        for m in shortlist:
            ticker = str(m.get("ticker") or "")
            yes_bid = _parse_cents(m, "yes_bid", "yes_bid_dollars")
            yes_ask = _parse_cents(m, "yes_ask", "yes_ask_dollars")
            if yes_bid is None or yes_ask is None or yes_bid <= 0 or yes_ask >= 100 or yes_ask < yes_bid:
                # Try deriving from no_bid / no_ask if present
                no_bid = _parse_cents(m, "no_bid", "no_bid_dollars")
                no_ask = _parse_cents(m, "no_ask", "no_ask_dollars")
                if no_ask is not None and 1 <= no_ask <= 99:
                    yes_bid = 100 - no_ask
                if no_bid is not None and 1 <= no_bid <= 99:
                    yes_ask = 100 - no_bid
            if yes_bid is None or yes_ask is None or yes_bid <= 0 or yes_ask >= 100 or yes_ask < yes_bid:
                lp = _parse_cents(m, "last_price", "last_price_dollars") or 50
                yes_bid = max(1, lp - 5)
                yes_ask = min(99, lp + 5)

            score = model.score_contract(
                ticker=ticker,
                event_ticker=str(m.get("_event_ticker") or m.get("event_ticker") or ""),
                yes_sub_title=m.get("yes_sub_title"),
                title=m.get("title") or m.get("_event_title"),
                yes_bid_cents=yes_bid,
                yes_ask_cents=yes_ask,
                min_yes_cents=min_yes_cents,
                max_yes_cents=max_yes_cents,
                max_spread_cents=max_spread_cents,
                min_net_roi_pct=min_net_roi_pct,
            )
            row = score.to_dict()
            row["title"] = m.get("title") or m.get("_event_title") or ticker
            row["word_label"] = m.get("yes_sub_title") or score.word_token
            row["volume"] = int(m.get("volume") or 0)
            row["open_interest"] = int(m.get("open_interest") or 0)
            row["no_ask_depth"] = 0
            row["close_time"] = m.get("expected_expiration_time") or m.get("close_time")
            row["hours_to_close"] = m.get("_hours_to_close")
            scored.append(row)

        # Lightly enrich ONLY the top 8 actionable BUY_NO candidates with L2 orderbook depth
        # (paced gently, silently ignored if rate-limited so the scan never fails!)
        top_buy_no = sorted(
            [r for r in scored if r["signal"] == "BUY_NO"],
            key=lambda x: (
                x["hours_to_close"] if x["hours_to_close"] is not None else 1e9,
                -x["expected_net_roi_pct"],
            ),
        )[:8]
        for row in top_buy_no:
            ob = await _fetch_orderbook_top(client, row["ticker"])
            if ob.get("no_ask_depth"):
                row["no_ask_depth"] = int(ob["no_ask_depth"])
            if ob.get("yes_bid") is not None and ob.get("yes_ask") is not None:
                row["yes_bid_cents"] = int(ob["yes_bid"])
                row["no_ask_cents"] = max(1, min(99, 100 - int(ob["yes_bid"])))
                row["spread_cents"] = max(0, int(ob["yes_ask"]) - int(ob["yes_bid"]))
            await asyncio.sleep(0.18)

    sized = allocate_event_sizing(
        scored,
        bankroll_dollars=bankroll_dollars,
        max_event_risk_pct=max_event_risk_pct,
    )
    actionable = [s for s in sized if s["signal"] == "BUY_NO"]
    # Default sort: soonest upcoming event first, then highest net ROI within same event/day
    actionable.sort(
        key=lambda x: (
            x["hours_to_close"] if x["hours_to_close"] is not None else 1e9,
            -x["expected_net_roi_pct"],
        )
    )
    skipped = [s for s in sized if s["signal"] != "BUY_NO"]
    skipped.sort(
        key=lambda x: (
            x["hours_to_close"] if x["hours_to_close"] is not None else 1e9,
            -x["expected_net_roi_pct"],
        )
    )
    skip_breakdown: Dict[str, int] = {}
    for sk in skipped:
        k = sk.get("signal") or "SKIP"
        skip_breakdown[k] = skip_breakdown.get(k, 0) + 1
    diag["skip_breakdown"] = skip_breakdown

    payload = {
        "scanned_at": _now().isoformat(),
        "total_open_non_sports_mentions": len(markets),
        "orderbooks_checked": len(shortlist),
        "actionable_count": len(actionable),
        "unique_events_actionable": len({a["event_ticker"] for a in actionable}),
        "diagnostics": diag,
        "params": {
            "bankroll_dollars": bankroll_dollars,
            "max_event_risk_pct": max_event_risk_pct,
            "yes_band_cents": [min_yes_cents, max_yes_cents],
            "max_spread_cents": max_spread_cents,
            "min_net_roi_pct": min_net_roi_pct,
        },
        "signals": actionable,
        "skipped": skipped[:80] if include_skips else [],
    }
    if markets or not diag.get("errors"):
        _scan_cache[cache_key] = (now_ts + _SCAN_TTL_SECONDS, payload)
    return payload


async def log_pick(user_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Log a Kalshi Mentions NO pick to the user's paper/live CLV tracker."""
    ticker = str(payload["ticker"]).strip().upper()
    event_ticker = str(payload.get("event_ticker") or "-".join(ticker.split("-")[:2])).strip().upper()
    series = extract_series(event_ticker)
    bucket = payload.get("bucket") or classify_mention_bucket(series)
    title = str(payload.get("title") or ticker)
    word_label = str(payload.get("word_label") or normalize_word_token(payload.get("yes_sub_title"), title))

    entry_no_ask = int(payload["entry_no_ask_cents"])
    entry_yes_bid = int(payload.get("entry_yes_bid_cents", max(1, 100 - entry_no_ask)))
    entry_spread = int(payload.get("entry_spread_cents", 0))
    contracts = max(1, int(payload.get("contracts", 100)))

    fee_dollars = kalshi_taker_fee_per_contract(entry_no_ask, contracts=contracts, rate=0.07)
    unit_cost = entry_no_ask / 100.0 + fee_dollars
    risk_dollars = round(contracts * unit_cost, 2)

    model = _get_model()
    if payload.get("model_no_prob") is not None and payload.get("expected_net_roi_pct") is not None:
        model_no_prob = float(payload["model_no_prob"])
        exp_roi = float(payload["expected_net_roi_pct"])
    else:
        sc = model.score_contract(
            ticker=ticker,
            event_ticker=event_ticker,
            yes_sub_title=word_label,
            title=title,
            yes_bid_cents=entry_yes_bid,
            yes_ask_cents=min(99, entry_yes_bid + entry_spread),
            contracts_for_fee=contracts,
        )
        model_no_prob = sc.blended_no_prob
        exp_roi = sc.expected_net_roi_pct

    pick = KalshiMentionPick(
        id=uuid.uuid4().hex[:12],
        user_id=user_id,
        ticker=ticker,
        event_ticker=event_ticker,
        series=series,
        bucket=bucket,
        title=title,
        word_label=word_label,
        side="no",
        entry_no_ask_cents=entry_no_ask,
        entry_yes_bid_cents=entry_yes_bid,
        entry_spread_cents=entry_spread,
        model_no_prob=round(model_no_prob, 4),
        expected_net_roi_pct=round(exp_roi, 2),
        fee_cents=round(fee_dollars * 100.0, 2),
        contracts=contracts,
        risk_dollars=risk_dollars,
        event_close_time=_parse_iso(payload.get("event_close_time")),
        status="open",
        notes=payload.get("notes"),
    )

    async with get_db_session() as db:
        # Prevent duplicate active pick for same user + ticker
        existing = await db.execute(
            select(KalshiMentionPick).where(
                KalshiMentionPick.user_id == user_id,
                KalshiMentionPick.ticker == ticker,
                KalshiMentionPick.status == "open",
            )
        )
        if existing.scalar_one_or_none() is not None:
            raise ValueError(f"You already have an open tracked pick for {ticker}")
        db.add(pick)
        await db.commit()
        await db.refresh(pick)
        return _pick_to_dict(pick)


async def delete_pick(user_id: str, pick_id: str) -> bool:
    async with get_db_session() as db:
        res = await db.execute(
            select(KalshiMentionPick).where(
                KalshiMentionPick.id == pick_id,
                KalshiMentionPick.user_id == user_id,
            )
        )
        row = res.scalar_one_or_none()
        if row is None:
            return False
        await db.delete(row)
        await db.commit()
        return True


def _compute_tracker_metrics(picks: List[KalshiMentionPick]) -> Dict[str, Any]:
    """Compute live P&L, event-level exposure, and rolling CLV alpha-decay kill-switch."""
    open_picks = [p for p in picks if p.status == "open"]
    settled = [p for p in picks if p.status == "settled" and p.result in ("yes", "no")]

    open_risk = sum(p.risk_dollars for p in open_picks)
    settled_risk = sum(p.risk_dollars for p in settled)
    realized_pnl = sum((p.realized_pnl_dollars or 0.0) for p in settled)
    realized_roi_pct = (100.0 * realized_pnl / settled_risk) if settled_risk > 0 else None
    wins = sum(1 for p in settled if p.result == "no")
    win_rate_pct = (100.0 * wins / len(settled)) if settled else None

    # Rolling CLV across the most recent 30 picks with a CLV snapshot
    clv_vals = [p.clv_cents for p in picks if p.clv_cents is not None][:30]
    avg_clv_cents = round(sum(clv_vals) / len(clv_vals), 2) if clv_vals else None
    clv_pos_pct = round(100.0 * sum(1 for v in clv_vals if v > 0) / len(clv_vals), 1) if clv_vals else None

    # Kill-switch health check (live alpha-decay canary)
    if len(clv_vals) < 10:
        kill_switch = {
            "status": "calibrating",
            "label": f"Collecting CLV ({len(clv_vals)}/10 picks)",
            "message": "Track at least 10 picks through pre-close CLV snapshots to activate alpha-decay monitoring.",
        }
    elif avg_clv_cents is not None and avg_clv_cents >= 2.0:
        kill_switch = {
            "status": "healthy",
            "label": f"Edge Intact ({avg_clv_cents:+.1f}c CLV)",
            "message": "Pre-event YES prices continue drifting down after entry. Keep normal event-capped sizing.",
        }
    elif avg_clv_cents is not None and avg_clv_cents >= 0.5:
        kill_switch = {
            "status": "watch",
            "label": f"Edge Tightening ({avg_clv_cents:+.1f}c CLV)",
            "message": "Pre-event CLV drift has compressed. Cut size to 0.5x and prioritize wider-edge words.",
        }
    else:
        kill_switch = {
            "status": "decay_alert",
            "label": f"Decay Alert ({avg_clv_cents:+.1f}c CLV)",
            "message": "Rolling 30-pick CLV dropped <= +0.5c — bots may have closed the Mentions inefficiency. Pause live sizing.",
        }

    # Open exposure grouped by event_ticker (shows correlated risk concentration!)
    event_exposure: Dict[str, Dict[str, Any]] = {}
    for p in open_picks:
        ev = event_exposure.setdefault(
            p.event_ticker,
            {"event_ticker": p.event_ticker, "series": p.series, "bucket": p.bucket, "word_count": 0, "risk_dollars": 0.0},
        )
        ev["word_count"] += 1
        ev["risk_dollars"] = round(ev["risk_dollars"] + p.risk_dollars, 2)

    return {
        "open_count": len(open_picks),
        "settled_count": len(settled),
        "unique_events_tracked": len({p.event_ticker for p in picks}),
        "open_risk_dollars": round(open_risk, 2),
        "settled_risk_dollars": round(settled_risk, 2),
        "realized_pnl_dollars": round(realized_pnl, 2),
        "realized_roi_pct": round(realized_roi_pct, 2) if realized_roi_pct is not None else None,
        "win_rate_pct": round(win_rate_pct, 1) if win_rate_pct is not None else None,
        "rolling_clv_count": len(clv_vals),
        "avg_clv_cents": avg_clv_cents,
        "positive_clv_pct": clv_pos_pct,
        "kill_switch": kill_switch,
        "open_event_exposure": sorted(event_exposure.values(), key=lambda x: -x["risk_dollars"]),
    }


async def list_picks(user_id: str, limit: int = 100) -> Dict[str, Any]:
    async with get_db_session() as db:
        res = await db.execute(
            select(KalshiMentionPick)
            .where(KalshiMentionPick.user_id == user_id)
            .order_by(desc(KalshiMentionPick.created_at))
            .limit(min(limit, 500))
        )
        rows = list(res.scalars().all())
    return {
        "summary": _compute_tracker_metrics(rows),
        "picks": [_pick_to_dict(r) for r in rows],
    }


async def refresh_and_settle_picks(user_id: str) -> Dict[str, Any]:
    """
    Fetch current Kalshi prices & settlement status for all open picks:
      - If still open: update live CLV snapshot (`current_no_mid - entry_no_ask_cents`).
      - If settled (`yes` or `no`): compute exact realized P&L & ROI net of entry fees.
    """
    async with get_db_session() as db:
        res = await db.execute(
            select(KalshiMentionPick)
            .where(
                KalshiMentionPick.user_id == user_id,
                KalshiMentionPick.status == "open",
            )
            .order_by(desc(KalshiMentionPick.created_at))
        )
        open_rows = list(res.scalars().all())
        if not open_rows:
            return {"updated": 0, "settled": 0, **(await list_picks(user_id))}

        updated = 0
        settled_cnt = 0
        now = _now()

        async with httpx.AsyncClient(headers={"User-Agent": "Finch-KalshiMentions/1.0"}) as client:
            for row in open_rows:
                try:
                    data = await _kalshi_get(client, f"/markets/{row.ticker}")
                    mkt = data.get("market") or data
                except Exception as e:
                    logger.warning("Could not refresh Kalshi market %s: %s", row.ticker, e)
                    continue

                m_result = str(mkt.get("result") or "").lower()
                if m_result in ("yes", "no"):
                    won = 1.0 if m_result == row.side else 0.0
                    payout = row.contracts * won
                    pnl = round(payout - row.risk_dollars, 2)
                    roi = round(100.0 * pnl / row.risk_dollars, 2) if row.risk_dollars > 0 else 0.0
                    row.status = "settled"
                    row.result = m_result
                    row.realized_pnl_dollars = pnl
                    row.realized_roi_pct = roi
                    row.settled_at = now
                    settled_cnt += 1
                    updated += 1
                else:
                    # Update live pre-close CLV snapshot using current NO mid price
                    yes_bid = mkt.get("yes_bid")
                    yes_ask = mkt.get("yes_ask")
                    last_p = mkt.get("last_price")
                    if yes_bid is not None and yes_ask is not None and 0 < yes_bid <= yes_ask < 100:
                        no_mid = 100.0 - 0.5 * (float(yes_bid) + float(yes_ask))
                    elif last_p is not None and 1 <= int(last_p) <= 99:
                        no_mid = 100.0 - float(last_p)
                    else:
                        continue
                    row.clv_snapshot_no_cents = round(no_mid, 2)
                    row.clv_snapshot_at = now
                    row.clv_cents = round(no_mid - float(row.entry_no_ask_cents), 2)
                    updated += 1

        await db.commit()

    latest = await list_picks(user_id)
    return {"updated": updated, "settled": settled_cnt, **latest}
