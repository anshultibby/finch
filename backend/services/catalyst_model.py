"""Catalyst / Post-Earnings Drift (Model B2) service layer.

Exposes the trained, walk-forward-validated PEAD model (`backend/ml/catalyst_drift/`)
to both Finch's web/mobile UI and the Robinhood MCP agent inside E2B sandboxes:
  - Audited 14-quarter OOS scorecard + weekly equity curve vs SPY
  - Live SPY 20-day uptrend regime check (`spy_ret_20d >= 0%`)
  - Cached live earnings scan scored by Model B2 with ATR entry/stop/target levels
  - Per-user PEAD Auto-Trader settings persisted in `UserSettings.settings`
"""
from __future__ import annotations

import asyncio
import json
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import select

from core.database import get_db_session
from crud.user_api_keys import get_or_create_user_settings
from models.jobs import ScheduledJob, SYS_PEAD_AUTOTRADER
from utils.logger import get_logger

logger = get_logger(__name__)

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_REPO_ROOT = _BACKEND_DIR.parent
_ARTIFACT_DIR = _BACKEND_DIR / "ml" / "catalyst_drift" / "artifacts"
_SCORECARD_CANDIDATES = [
    _ARTIFACT_DIR / "public_scorecard.json",
    _REPO_ROOT / "research" / "catalyst_drift" / "public_scorecard.json",
]

_PEAD_SETTINGS_KEY = "pead_autotrader"

DEFAULT_AUTOTRADER_CONFIG: Dict[str, Any] = {
    "enabled": False,
    # Default safe mode: require approval unless user explicitly opts into direct
    # live order placement on their Robinhood Agentic account.
    "auto_execute": False,
    "risk_pct": 1.0,              # % of account equity risked per trade (to -1.5x ATR stop)
    "max_trade_dollars": 500.0,   # hard dollar cap per position
    "max_open_positions": 4,      # max concurrent PEAD positions
    "liquidity_focus": "small_mid",  # "small" ($2M-$25M/d) | "small_mid" ($2M-$150M/d) | "all"
    "require_spy_uptrend": True,  # stand down when SPY 20d return < 0%
    "only_top10": True,           # strictly enforce Model B2 Top-10% cutoff
}

# Short in-memory TTL caches so dashboard refreshes & agent checks stay instant.
_regime_cache: Optional[Tuple[float, Dict[str, Any]]] = None
_REGIME_TTL_SECONDS = 900  # 15 min

_scan_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_SCAN_TTL_SECONDS = 300  # 5 min


def _load_scorecard_file() -> Dict[str, Any]:
    for p in _SCORECARD_CANDIDATES:
        if p.exists():
            with p.open("r", encoding="utf-8") as f:
                return json.load(f)
    raise FileNotFoundError(
        "Audited scorecard not found in backend/ml/catalyst_drift/artifacts/public_scorecard.json"
    )


def _fetch_spy_regime_sync() -> Dict[str, Any]:
    """Compute live SPY 20-trading-day return & volatility from FMP historical bars."""
    from ml.catalyst_drift.fmp_client import FMPClient
    from ml.catalyst_drift.features import parse_bars_arrays
    import numpy as np

    today = date.today()
    start = (today - timedelta(days=50)).isoformat()
    end = today.isoformat()

    client = FMPClient(calls_per_second=3.5)
    hist = client.historical_prices("SPY", start, end)
    arr = parse_bars_arrays(hist)
    if arr is None or len(arr["close"]) < 21:
        return {
            "available": False,
            "spy_uptrend": None,
            "spy_ret_20d_pct": None,
            "spy_vol_20d_pct": None,
            "spy_close": None,
            "as_of": None,
            "label": "Regime unavailable",
        }

    closes = arr["close"]
    dates = arr["dates"]
    ret_20d = float((closes[-1] / closes[-21] - 1.0) * 100.0)
    daily_rets = np.diff(closes[-21:]) / closes[-21:-1]
    vol_20d = float(np.std(daily_rets, ddof=1) * np.sqrt(252) * 100.0)
    uptrend = ret_20d >= 0.0
    return {
        "available": True,
        "spy_uptrend": uptrend,
        "spy_ret_20d_pct": round(ret_20d, 2),
        "spy_vol_20d_pct": round(vol_20d, 1),
        "spy_close": round(float(closes[-1]), 2),
        "as_of": str(dates[-1]),
        "label": "SPY Uptrend — Gate OPEN" if uptrend else "SPY Pullback — Stand Down",
    }


async def get_spy_regime(force_refresh: bool = False) -> Dict[str, Any]:
    global _regime_cache
    now = time.time()
    if not force_refresh and _regime_cache and _regime_cache[0] > now:
        return _regime_cache[1]
    try:
        data = await asyncio.to_thread(_fetch_spy_regime_sync)
    except Exception as e:
        logger.warning(f"SPY regime fetch failed: {e}")
        data = {
            "available": False,
            "spy_uptrend": None,
            "spy_ret_20d_pct": None,
            "spy_vol_20d_pct": None,
            "spy_close": None,
            "as_of": None,
            "label": "Regime unavailable",
        }
    _regime_cache = (now + _REGIME_TTL_SECONDS, data)
    return data


async def get_scorecard_payload() -> Dict[str, Any]:
    """Return the audited 14-quarter OOS scorecard + live SPY regime + model metadata."""
    raw = await asyncio.to_thread(_load_scorecard_file)
    regime = await get_spy_regime()
    return {
        "model_name": "Catalyst Drift — Model B2 (Calibrated HGB +2R Target)",
        "model_id": raw.get("strategy", "hgb_target_top10"),
        "generated_at": raw.get("generated_at"),
        "window": raw.get("window"),
        "scoring_rules": raw.get("scoring_rules"),
        "regime": regime,
        "scorecard": raw.get("scorecard"),
        "by_liquidity": raw.get("by_liquidity"),
        "by_year": raw.get("by_year"),
        "by_catalyst": raw.get("by_catalyst"),
        "equity_curve_weekly": raw.get("equity_curve_weekly", []),
        "recent_ideas": raw.get("recent_ideas", [])[:25],
        "highlights": {
            "small_liquid_alpha_pct": 2.00,
            "small_liquid_hit_rate_pct": 37.6,
            "small_liquid_sharpe": 1.17,
            "small_liquid_p_value": 0.0198,
            "all_tiers_alpha_pct": 0.86,
            "all_tiers_sharpe": 0.94,
            "all_tiers_p_value": 0.0458,
            "baseline_beats_alpha_pct": -0.42,
            "entry_window_et": "3:45–4:00 PM ET (reaction day close)",
            "schedule_et": "Weekdays at 3:35 PM ET",
        },
    }


def _matches_liquidity(tier: str, focus: str) -> bool:
    t = (tier or "").lower()
    if focus == "small":
        return "small" in t
    if focus == "small_mid":
        return "small" in t or "mid" in t
    return True


async def run_live_scan(
    *,
    days_back: int = 5,
    top_n: int = 20,
    only_beats: bool = True,
    liquidity_focus: str = "small_mid",
    refresh: bool = False,
) -> Dict[str, Any]:
    """Run Model B2 over recent FMP earnings with short TTL caching."""
    cache_key = f"{days_back}:{top_n}:{only_beats}"
    now = time.time()
    cached = _scan_cache.get(cache_key)
    if not refresh and cached and cached[0] > now:
        result = dict(cached[1])
    else:
        from ml.catalyst_drift.predict import scan_live_earnings

        result = await asyncio.to_thread(
            scan_live_earnings,
            days_back=days_back,
            top_n=top_n,
            only_beats=only_beats,
        )
        _scan_cache[cache_key] = (now + _SCAN_TTL_SECONDS, result)

    regime = await get_spy_regime(force_refresh=refresh)
    cands: List[Dict[str, Any]] = result.get("candidates", [])
    qualifying = [
        c for c in cands
        if c.get("passes_target_top10_cutoff")
        and _matches_liquidity(c.get("liquidity_tier", ""), liquidity_focus)
    ]

    return {
        **result,
        "regime": regime,
        "liquidity_focus": liquidity_focus,
        "qualifying_count": len(qualifying),
        "qualifying_candidates": qualifying,
    }


# ── Per-user PEAD Auto-Trader settings ───────────────────────────────────────

def _sanitize_config(raw: Dict[str, Any]) -> Dict[str, Any]:
    cfg = dict(DEFAULT_AUTOTRADER_CONFIG)
    if not isinstance(raw, dict):
        return cfg
    if "enabled" in raw:
        cfg["enabled"] = bool(raw["enabled"])
    if "auto_execute" in raw:
        cfg["auto_execute"] = bool(raw["auto_execute"])
    if "risk_pct" in raw:
        cfg["risk_pct"] = round(min(max(float(raw["risk_pct"]), 0.25), 5.0), 2)
    if "max_trade_dollars" in raw:
        cfg["max_trade_dollars"] = round(min(max(float(raw["max_trade_dollars"]), 25.0), 50_000.0), 2)
    if "max_open_positions" in raw:
        cfg["max_open_positions"] = min(max(int(raw["max_open_positions"]), 1), 10)
    if raw.get("liquidity_focus") in ("small", "small_mid", "all"):
        cfg["liquidity_focus"] = raw["liquidity_focus"]
    if "require_spy_uptrend" in raw:
        cfg["require_spy_uptrend"] = bool(raw["require_spy_uptrend"])
    if "only_top10" in raw:
        cfg["only_top10"] = bool(raw["only_top10"])
    return cfg


async def get_autotrader_config(user_id: str) -> Dict[str, Any]:
    async with get_db_session() as db:
        row = await get_or_create_user_settings(db, user_id)
        stored = (row.settings or {}).get(_PEAD_SETTINGS_KEY, {})
    return _sanitize_config(stored)


async def save_autotrader_config(user_id: str, updates: Dict[str, Any]) -> Dict[str, Any]:
    async with get_db_session() as db:
        row = await get_or_create_user_settings(db, user_id)
        current = dict((row.settings or {}).get(_PEAD_SETTINGS_KEY, {}))
        merged = _sanitize_config({**current, **{k: v for k, v in updates.items() if v is not None}})
        row.settings = {**(row.settings or {}), _PEAD_SETTINGS_KEY: merged}
        await db.commit()
    return merged


async def get_autotrader_status(user_id: str) -> Dict[str, Any]:
    """Full status payload for the UI: config + ScheduledJob + Robinhood MCP connection."""
    from services import robinhood_auth

    cfg = await get_autotrader_config(user_id)
    regime = await get_spy_regime()

    job_info: Optional[Dict[str, Any]] = None
    async with get_db_session() as db:
        row = (await db.execute(
            select(ScheduledJob).where(
                ScheduledJob.user_id == user_id,
                ScheduledJob.system_key == SYS_PEAD_AUTOTRADER,
            )
        )).scalars().first()
        if row:
            job_info = {
                "id": row.id,
                "name": row.name,
                "status": row.status,
                "run_at": row.run_at.isoformat() if row.run_at else None,
                "recurrence": row.recurrence,
                "last_run_at": row.last_run_at.isoformat() if row.last_run_at else None,
                "run_count": row.run_count or 0,
                "last_error": row.last_error,
            }

    rh_status: Dict[str, Any] = {
        "is_connected": False,
        "account_number": None,
        "total_value": None,
        "buying_power": None,
    }
    try:
        if await robinhood_auth.is_connected(user_id):
            rh_status["is_connected"] = True
            acct_data = await robinhood_auth.get_connected_accounts(user_id)
            agentic = acct_data.get("agentic_account") or {}
            pf = acct_data.get("portfolio") or {}
            bp = pf.get("buying_power")
            bp_val = bp.get("buying_power") if isinstance(bp, dict) else bp
            rh_status["account_number"] = agentic.get("account_number")
            rh_status["total_value"] = pf.get("total_value")
            rh_status["buying_power"] = bp_val
    except Exception as e:
        logger.warning(f"PEAD autotrader Robinhood status lookup failed for {user_id}: {e}")

    return {
        "config": cfg,
        "job": job_info,
        "robinhood": rh_status,
        "regime": regime,
    }
