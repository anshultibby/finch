"""Kalshi Non-Sports Mentions Tracker & Live Scanner API routes (Engine 3)."""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from auth.dependencies import get_current_user_id
from services import kalshi_mentions
from utils.logger import get_logger

logger = get_logger(__name__)

router = APIRouter(prefix="/kalshi-mentions", tags=["kalshi-mentions"])


class LogMentionPickRequest(BaseModel):
    ticker: str = Field(..., min_length=3, max_length=120)
    event_ticker: Optional[str] = Field(default=None, max_length=120)
    bucket: Optional[str] = None
    title: Optional[str] = None
    word_label: Optional[str] = None
    entry_no_ask_cents: int = Field(..., ge=1, le=99)
    entry_yes_bid_cents: Optional[int] = Field(default=None, ge=1, le=99)
    entry_spread_cents: int = Field(default=2, ge=0, le=50)
    model_no_prob: Optional[float] = Field(default=None, ge=0.01, le=0.99)
    expected_net_roi_pct: Optional[float] = None
    contracts: int = Field(default=100, ge=1, le=100_000)
    event_close_time: Optional[str] = None
    notes: Optional[str] = Field(default=None, max_length=500)


@router.get("/overview")
async def get_mentions_overview():
    """Public audited 16-shard OOS scorecard, calibration curve, and Empirical Bayes priors."""
    try:
        return await kalshi_mentions.get_overview_payload()
    except Exception as e:
        logger.error(f"Kalshi mentions overview failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to load Kalshi mentions overview")


@router.get("/live-preview")
async def live_preview_mentions():
    """Public read-only cached preview of live Kalshi non-sports Mentions setups & scan diagnostics."""
    try:
        return await kalshi_mentions.scan_live_mentions(include_skips=True, refresh=False)
    except Exception as e:
        logger.error(f"Kalshi mentions live preview failed: {e}", exc_info=True)
        raise HTTPException(status_code=502, detail=f"Kalshi live preview failed: {e}")


@router.get("/scan")
async def scan_mentions(
    bankroll_dollars: float = Query(default=10_000.0, ge=100.0, le=10_000_000.0),
    max_event_risk_pct: float = Query(default=2.0, ge=0.25, le=10.0),
    min_yes_cents: int = Query(default=15, ge=1, le=90),
    max_yes_cents: int = Query(default=85, ge=10, le=99),
    max_spread_cents: int = Query(default=6, ge=1, le=20),
    min_net_roi_pct: float = Query(default=4.0, ge=-5.0, le=50.0),
    min_hours_to_close: float = Query(default=-1.0, ge=-24.0, le=168.0),
    max_hours_to_close: float = Query(default=87600.0, ge=6.0, le=175200.0),
    include_skips: bool = Query(default=False),
    refresh: bool = Query(default=False),
    user_id: str = Depends(get_current_user_id),
):
    """Scan live open Kalshi non-sports Mentions order books and return fee-adjusted BUY NO setups."""
    try:
        return await kalshi_mentions.scan_live_mentions(
            bankroll_dollars=bankroll_dollars,
            max_event_risk_pct=max_event_risk_pct,
            min_yes_cents=min_yes_cents,
            max_yes_cents=max_yes_cents,
            max_spread_cents=max_spread_cents,
            min_net_roi_pct=min_net_roi_pct,
            min_hours_to_close=min_hours_to_close,
            max_hours_to_close=max_hours_to_close,
            include_skips=include_skips,
            refresh=refresh,
        )
    except Exception as e:
        logger.error(f"Kalshi mentions live scan failed for {user_id}: {e}", exc_info=True)
        raise HTTPException(status_code=502, detail=f"Kalshi live scan failed: {e}")


@router.get("/picks")
async def list_mention_picks(
    limit: int = Query(default=100, ge=1, le=500),
    user_id: str = Depends(get_current_user_id),
):
    """List the user's tracked Kalshi Mentions picks, realized P&L, and live CLV decay monitor."""
    try:
        return await kalshi_mentions.list_picks(user_id, limit=limit)
    except Exception as e:
        logger.error(f"Kalshi mentions list picks failed for {user_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to load tracked picks")


@router.post("/picks")
async def create_mention_pick(
    body: LogMentionPickRequest,
    user_id: str = Depends(get_current_user_id),
):
    """Log a Kalshi Mentions NO pick to the paper/live tracker."""
    try:
        return await kalshi_mentions.log_pick(user_id, body.model_dump(exclude_none=True))
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except Exception as e:
        logger.error(f"Kalshi mentions log pick failed for {user_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to log pick: {e}")


@router.delete("/picks/{pick_id}")
async def remove_mention_pick(
    pick_id: str,
    user_id: str = Depends(get_current_user_id),
):
    """Delete a tracked Kalshi Mentions pick."""
    deleted = await kalshi_mentions.delete_pick(user_id, pick_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Pick not found")
    return {"deleted": True, "id": pick_id}


@router.post("/picks/refresh")
async def refresh_mention_picks(user_id: str = Depends(get_current_user_id)):
    """Refresh live pre-close CLV snapshots and auto-settle resolved picks from Kalshi."""
    try:
        return await kalshi_mentions.refresh_and_settle_picks(user_id)
    except Exception as e:
        logger.error(f"Kalshi mentions refresh failed for {user_id}: {e}", exc_info=True)
        raise HTTPException(status_code=502, detail=f"Refresh failed: {e}")
