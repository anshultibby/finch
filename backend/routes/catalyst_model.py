"""Catalyst Drift (Model B2) API routes — audited scorecard, live scan, and Robinhood MCP auto-trader."""
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from auth.dependencies import get_current_user_id
from services import catalyst_model, system_jobs
from utils.logger import get_logger

logger = get_logger(__name__)

router = APIRouter(prefix="/catalyst-model", tags=["catalyst-model"])


class AutoTraderConfigUpdate(BaseModel):
    enabled: Optional[bool] = None
    auto_execute: Optional[bool] = None
    risk_pct: Optional[float] = Field(default=None, ge=0.25, le=5.0)
    max_trade_dollars: Optional[float] = Field(default=None, ge=25.0, le=50_000.0)
    max_open_positions: Optional[int] = Field(default=None, ge=1, le=10)
    liquidity_focus: Optional[Literal["small", "small_mid", "all"]] = None
    require_spy_uptrend: Optional[bool] = None
    only_top10: Optional[bool] = None


@router.get("/scorecard")
async def get_scorecard():
    """Public audited 14-quarter walk-forward OOS scorecard + live SPY regime."""
    try:
        return await catalyst_model.get_scorecard_payload()
    except FileNotFoundError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except Exception as e:
        logger.error(f"Catalyst model scorecard failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to load catalyst model scorecard")


@router.get("/scan")
async def scan_earnings(
    days_back: int = Query(default=5, ge=1, le=21),
    top_n: int = Query(default=20, ge=1, le=50),
    only_beats: bool = Query(default=True),
    liquidity_focus: Literal["small", "small_mid", "all"] = Query(default="small_mid"),
    refresh: bool = Query(default=False),
    user_id: str = Depends(get_current_user_id),
):
    """Run calibrated Model B2 over recent FMP earnings and return ranked setups + ATR levels."""
    try:
        return await catalyst_model.run_live_scan(
            days_back=days_back,
            top_n=top_n,
            only_beats=only_beats,
            liquidity_focus=liquidity_focus,
            refresh=refresh,
        )
    except Exception as e:
        logger.error(f"Catalyst model live scan failed for {user_id}: {e}", exc_info=True)
        raise HTTPException(status_code=502, detail=f"Live scan failed: {e}")


@router.get("/autotrader")
async def get_autotrader(user_id: str = Depends(get_current_user_id)):
    """Current PEAD Model B2 auto-trader configuration, job status, and Robinhood MCP link."""
    try:
        return await catalyst_model.get_autotrader_status(user_id)
    except Exception as e:
        logger.error(f"PEAD autotrader status failed for {user_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to load auto-trader status")


@router.post("/autotrader")
async def update_autotrader(
    body: AutoTraderConfigUpdate,
    user_id: str = Depends(get_current_user_id),
):
    """Save PEAD Model B2 auto-trader settings and enable/pause the 3:35 PM ET Robinhood MCP job."""
    try:
        updates = body.model_dump(exclude_none=True)
        cfg = await catalyst_model.save_autotrader_config(user_id, updates)
        await system_jobs.configure_pead_autotrader(user_id, cfg)
        return await catalyst_model.get_autotrader_status(user_id)
    except Exception as e:
        logger.error(f"PEAD autotrader update failed for {user_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to configure auto-trader: {e}")


@router.post("/autotrader/run-now")
async def run_autotrader_now(user_id: str = Depends(get_current_user_id)):
    """Trigger an immediate one-off PEAD Model B2 run through the Robinhood MCP agent."""
    try:
        cfg = await catalyst_model.get_autotrader_config(user_id)
        job_id = await system_jobs.trigger_pead_autotrader_now(user_id, cfg)
        return {
            "success": True,
            "job_id": job_id,
            "message": "Catalyst Drift (Model B2) Robinhood agent run queued — check Recent Activity or Automations in a moment.",
        }
    except Exception as e:
        logger.error(f"PEAD autotrader run-now failed for {user_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to trigger run: {e}")
