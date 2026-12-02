"""Biotech Clinical Trial & FDA Outcome Odds API routes (Engine 2)."""
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from auth.dependencies import get_current_user_id
from services import biotech_model
from utils.logger import get_logger

logger = get_logger(__name__)

router = APIRouter(prefix="/biotech-model", tags=["biotech-model"])


@router.get("/overview")
async def get_biotech_overview():
    """Public audited OOS validation metrics + featured active Phase 3 biotech trial odds."""
    try:
        return await biotech_model.get_overview_payload()
    except Exception as e:
        logger.error(f"Biotech model overview failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to load biotech model overview")


@router.get("/search")
async def search_biotech_trials(
    ticker: Optional[str] = Query(default=None, description="Public biotech ticker, e.g. VKTX"),
    sponsor: Optional[str] = Query(default=None, description="Sponsor company name"),
    condition: Optional[str] = Query(default=None, description="Disease/indication"),
    phase: Literal["PHASE2", "PHASE3"] = Query(default="PHASE3"),
    limit: int = Query(default=8, ge=1, le=20),
    user_id: str = Depends(get_current_user_id),
):
    """Search active industry Phase 2/3 trials on ClinicalTrials.gov v2."""
    if not any([ticker, sponsor, condition]):
        raise HTTPException(status_code=400, detail="Provide at least one of ticker, sponsor, or condition")
    try:
        return await biotech_model.search_trials(
            ticker=ticker, sponsor=sponsor, condition=condition, phase=phase, limit=limit
        )
    except Exception as e:
        logger.error(f"Biotech trial search failed for {user_id}: {e}", exc_info=True)
        raise HTTPException(status_code=502, detail=f"ClinicalTrials.gov search failed: {e}")


@router.get("/score")
async def score_biotech_trial(
    nct_id: str = Query(..., min_length=6, max_length=20, description="ClinicalTrials.gov NCT ID"),
    ticker: Optional[str] = Query(default=None, description="Optional ticker for live ATM options implied move"),
    kalshi_yes_price: Optional[float] = Query(default=None, ge=0.01, le=0.99),
    upside_pct: Optional[float] = Query(default=None, gt=0.0, le=5.0),
    downside_pct: Optional[float] = Query(default=None, gt=0.0, le=0.99),
    completed: bool = Query(default=False, description="Use post-completion Phase 3 -> FDA model (0.814 AUC)"),
    refresh: bool = Query(default=False),
    user_id: str = Depends(get_current_user_id),
):
    """Score any live ClinicalTrials.gov trial with calibrated FDA/completion odds + options/Kalshi edge."""
    try:
        return await biotech_model.score_trial(
            nct_id=nct_id,
            ticker=ticker,
            kalshi_yes_price=kalshi_yes_price,
            upside_pct=upside_pct,
            downside_pct=downside_pct,
            completed_mode=completed,
            refresh=refresh,
        )
    except Exception as e:
        logger.error(f"Biotech trial scoring failed for {nct_id} ({user_id}): {e}", exc_info=True)
        raise HTTPException(status_code=502, detail=f"Could not score {nct_id}: {e}")
