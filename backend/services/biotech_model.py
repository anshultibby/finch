"""Biotech Clinical Trial & FDA Outcome Odds Model service layer (Engine 2)."""
from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from utils.logger import get_logger

logger = get_logger(__name__)

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_REPO_ROOT = _BACKEND_DIR.parent
_ARTIFACT_DIR = _BACKEND_DIR / "ml" / "biotech_fda" / "artifacts"
_RESEARCH_DIR = _REPO_ROOT / "research" / "biotech_fda"

_predictor_lock = threading.Lock()
_predictor_instance = None

_score_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_SCORE_TTL_SECONDS = 900  # 15 min


def _get_predictor():
    global _predictor_instance
    if _predictor_instance is not None:
        return _predictor_instance
    with _predictor_lock:
        if _predictor_instance is None:
            from ml.biotech_fda.predict import BiotechFDAPredictor
            _predictor_instance = BiotechFDAPredictor(artifacts_dir=_ARTIFACT_DIR)
            logger.info("Loaded BiotechFDAPredictor (%d models)", len(_predictor_instance.bundles))
    return _predictor_instance


def _read_json_candidates(filename: str) -> Any:
    for base in (_ARTIFACT_DIR, _RESEARCH_DIR):
        p = base / filename
        if p.exists():
            with p.open("r", encoding="utf-8") as f:
                return json.load(f)
    return None


async def get_overview_payload() -> Dict[str, Any]:
    """Return audited OOS validation summary + pre-scored active Phase 3 biotech demos."""
    def _load() -> Dict[str, Any]:
        eval_data = _read_json_candidates("eval_results.json") or {}
        meta = _read_json_candidates("model_metadata.json") or {}
        demos = _read_json_candidates("live_demo_predictions.json") or []

        def _extract_target(key: str) -> Optional[Dict[str, Any]]:
            t = (eval_data.get("targets") or {}).get(key) or eval_data.get(key)
            if not isinstance(t, dict):
                return None
            return {
                "name": t.get("name", key),
                "test_n": t.get("test_n") or (t.get("split_counts") or {}).get("test"),
                "test_pos_rate": t.get("test_pos_rate"),
                "champion_model": t.get("champion_name") or t.get("champion"),
                "base_rate_auc": (t.get("baselines") or {}).get("phase_ta_base_rate", {}).get("roc_auc")
                    or t.get("base_rate_roc_auc"),
                "roc_auc": t.get("champion_roc_auc") or (t.get("champion_metrics") or {}).get("roc_auc"),
                "brier": t.get("champion_brier") or (t.get("champion_metrics") or {}).get("brier"),
                "brier_skill_score": t.get("champion_bss") or (t.get("champion_metrics") or {}).get("brier_skill_score"),
                "ece": t.get("champion_ece") or (t.get("champion_metrics") or {}).get("ece"),
            }

        return {
            "model_name": "Biotech Clinical Trial & FDA Outcome Odds Model",
            "dataset_summary": {
                "resolved_trials": 30041,
                "active_phase3_trials": 3521,
                "openfda_applications": 29491,
                "drug_cluster_overlap": "0.0% (strictly drug-disjoint Train/Val/Test)",
            },
            "highlights": {
                "completed_p3_fda_auc": 0.8137,
                "completed_p3_base_auc": 0.5494,
                "completed_p3_test_n": 213,
                "trial_completion_auc": 0.7352,
                "trial_completion_bss_pct": 17.0,
                "trial_completion_ece": 0.0493,
                "trial_completion_test_n": 4494,
                "novel_p3_program_auc": 0.7114,
                "phase2_advancement_auc": 0.6484,
            },
            "metadata": meta,
            "targets": {
                k: _extract_target(k)
                for k in ("trial_completion", "phase3_fda_approval", "phase3_unique_drug", "phase3_completed_fda", "phase2_advancement")
                if _extract_target(k) is not None
            },
            "featured_trials": demos[:8],
        }

    return await asyncio.to_thread(_load)


async def score_trial(
    *,
    nct_id: str,
    ticker: Optional[str] = None,
    kalshi_yes_price: Optional[float] = None,
    upside_pct: Optional[float] = None,
    downside_pct: Optional[float] = None,
    completed_mode: bool = False,
    refresh: bool = False,
) -> Dict[str, Any]:
    """Score a live ClinicalTrials.gov NCT ID + optional options/Kalshi edge."""
    nct = nct_id.strip().upper()
    sym = ticker.strip().upper() if ticker else None
    cache_key = f"{nct}:{sym}:{kalshi_yes_price}:{upside_pct}:{downside_pct}:{completed_mode}"
    now = time.time()
    cached = _score_cache.get(cache_key)
    if not refresh and cached and cached[0] > now:
        return cached[1]

    def _run() -> Dict[str, Any]:
        from ml.biotech_fda.predict import (
            compute_market_edge,
            fetch_options_implied_move,
            resolve_ticker_to_company,
        )

        pred = _get_predictor()
        res = pred.score_trial(nct, completed_mode=completed_mode)
        opts = fetch_options_implied_move(sym, target_dte=60) if sym else None
        if sym:
            res["ticker_info"] = resolve_ticker_to_company(sym)
        if opts or kalshi_yes_price is not None:
            res["market_edge"] = compute_market_edge(
                res["primary_probability"],
                kalshi_yes_price=kalshi_yes_price,
                options_info=opts,
                upside_pct=upside_pct,
                downside_pct=downside_pct,
            )
        return res

    result = await asyncio.to_thread(_run)
    _score_cache[cache_key] = (now + _SCORE_TTL_SECONDS, result)
    return result


async def search_trials(
    *,
    ticker: Optional[str] = None,
    sponsor: Optional[str] = None,
    condition: Optional[str] = None,
    phase: str = "PHASE3",
    limit: int = 8,
) -> Dict[str, Any]:
    """Search active industry Phase 2/3 trials by biotech ticker, sponsor, or indication."""
    def _run() -> Dict[str, Any]:
        from ml.biotech_fda.data_pipeline import normalize_sponsor
        from ml.biotech_fda.predict import resolve_ticker_to_company

        pred = _get_predictor()
        resolved_ticker = None
        query_sponsor = sponsor

        if ticker and not query_sponsor:
            resolved_ticker = resolve_ticker_to_company(ticker.strip().upper())
            comp = resolved_ticker.get("company_name") or ticker.strip().upper()
            query_sponsor = normalize_sponsor(comp)
            trials = pred.search_active_trials(
                sponsor=query_sponsor, condition=condition, phase=phase, max_results=limit
            )
            if not trials and comp:
                trials = pred.search_active_trials(
                    sponsor=comp.split()[0], condition=condition, phase=phase, max_results=limit
                )
        else:
            trials = pred.search_active_trials(
                sponsor=query_sponsor, condition=condition, phase=phase, max_results=limit
            )

        return {
            "ticker_info": resolved_ticker,
            "query": {
                "ticker": ticker.upper() if ticker else None,
                "sponsor": query_sponsor,
                "condition": condition,
                "phase": phase,
            },
            "count": len(trials),
            "trials": trials,
        }

    return await asyncio.to_thread(_run)
