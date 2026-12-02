"""Trade Autopsy & Personal Mistake Guard API routes (Engine 1)."""
from __future__ import annotations

import time
from typing import Any, Dict, Literal, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from auth.dependencies import get_current_user_id
from services import trade_autopsy
from utils.logger import get_logger

logger = get_logger(__name__)

router = APIRouter(prefix="/trade-autopsy", tags=["trade-autopsy"])

# Per-user in-memory TTL cache (15 min) so Mistake Guard checks execute in <1 ms
# after the initial autopsy run.
_autopsy_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_CACHE_TTL_SECONDS = 900


class PlannedTradeRequest(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=15)
    side: Literal["BUY", "SELL"] = "BUY"
    amount: float = Field(..., gt=0)
    current_day_change_pct: Optional[float] = None
    rvol: Optional[float] = None
    recent_5d_return_pct: Optional[float] = None
    intended_hold_days: Optional[int] = Field(default=None, ge=0, le=365)
    last_closed_trade_pnl: Optional[float] = None
    days_since_last_loss: Optional[int] = Field(default=None, ge=0, le=365)


async def _get_or_compute_autopsy(
    user_id: str,
    *,
    limit: int = 500,
    source: str = "auto",
    refresh: bool = False,
) -> Dict[str, Any]:
    cache_key = f"{user_id}:{source}:{limit}"
    now = time.time()
    cached = _autopsy_cache.get(cache_key)
    if not refresh and cached and cached[0] > now:
        return cached[1]
    result = await trade_autopsy.run_trade_autopsy_for_user(
        user_id, limit=limit, source=source
    )
    _autopsy_cache[cache_key] = (now + _CACHE_TTL_SECONDS, result)
    return result


@router.get("")
async def get_trade_autopsy(
    limit: int = Query(default=500, ge=10, le=2000),
    source: Literal["auto", "recent_trades", "db"] = Query(default="auto"),
    refresh: bool = Query(default=False),
    user_id: str = Depends(get_current_user_id),
):
    """Run (or return cached) 60-Second Brokerage Trade Autopsy for the signed-in user."""
    try:
        result = await _get_or_compute_autopsy(
            user_id, limit=limit, source=source, refresh=refresh
        )
        # Keep response compact by capping full per-trade list to latest 100 while
        # preserving complete summary, behavioral buckets, leaks, edge, and open lots.
        out = dict(result)
        if isinstance(out.get("closed_trades"), list) and len(out["closed_trades"]) > 100:
            out["closed_trades"] = out["closed_trades"][-100:]
        out["markdown_summary"] = trade_autopsy.render_autopsy_markdown(result)
        return out
    except Exception as e:
        logger.error(f"Trade autopsy failed for {user_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Trade autopsy failed: {e}")


@router.post("/guard")
async def evaluate_mistake_guard(
    body: PlannedTradeRequest,
    source: Literal["auto", "recent_trades", "db"] = Query(default="auto"),
    user_id: str = Depends(get_current_user_id),
):
    """Evaluate a planned trade strictly against this user's own historical losing leaks."""
    try:
        autopsy = await _get_or_compute_autopsy(user_id, limit=500, source=source, refresh=False)
        planned: Dict[str, Any] = {
            "symbol": body.symbol.upper().strip(),
            "side": body.side.upper(),
            "amount": float(body.amount),
        }
        if body.current_day_change_pct is not None:
            planned["current_day_change_pct"] = body.current_day_change_pct
        if body.rvol is not None:
            planned["rvol"] = body.rvol
        if body.recent_5d_return_pct is not None:
            planned["recent_5d_return_pct"] = body.recent_5d_return_pct
        if body.intended_hold_days is not None:
            planned["intended_hold_days"] = body.intended_hold_days
        if body.last_closed_trade_pnl is not None:
            planned["last_closed_trade_pnl"] = body.last_closed_trade_pnl
        if body.days_since_last_loss is not None:
            planned["days_since_last_loss"] = body.days_since_last_loss

        # Best-effort live quote enrichment if caller omitted today's move or RVOL
        if "current_day_change_pct" not in planned or "rvol" not in planned:
            try:
                from services.monitoring.inputs import batch_quotes
                qmap = await batch_quotes([planned["symbol"]])
                q = qmap.get(planned["symbol"])
                if q:
                    if "current_day_change_pct" not in planned and q.get("changesPercentage") is not None:
                        planned["current_day_change_pct"] = round(float(q["changesPercentage"]), 2)
                    if "rvol" not in planned and q.get("volume") and q.get("avgVolume"):
                        planned["rvol"] = round(float(q["volume"]) / max(float(q["avgVolume"]), 1.0), 2)
            except Exception:
                pass

        verdict = trade_autopsy.evaluate_planned_trade(autopsy, planned)
        return {
            "planned": planned,
            "autopsy_closed_count": (autopsy.get("summary") or {}).get("closed_trade_count", 0),
            "guard": verdict,
        }
    except Exception as e:
        logger.error(f"Mistake guard evaluation failed for {user_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Mistake guard failed: {e}")
