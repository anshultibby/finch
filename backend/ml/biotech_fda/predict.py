"""
Live inference & Market-Implied Edge Scorer for Engine 2:
Calibrated Biotech Clinical Trial & FDA Outcome Odds Model.

Given an NCT ID (or public biotech stock ticker), fetches the live
ClinicalTrials.gov v2 protocol + sponsor/drug historical track record,
outputs calibrated outcome probabilities + top local feature drivers +
therapeutic-area base-rate comparisons, and compares model odds against:
  1. Live equity options ATM straddle implied move (MarketData.app)
  2. Prediction market / Kalshi YES contract price
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
import requests

from . import ARTIFACTS_DIR, CACHE_DIR, REPO_ROOT
from .data_pipeline import (
    CTGOV_BASE,
    _is_cber_biologic,
    _is_vaccine_study,
    load_openfda_registry,
    normalize_sponsor,
    parse_study_record,
)
from .features import build_feature_matrix


def _load_env_key(key_name: str) -> str | None:
    """Read an API key from environment or backend/.env without ever printing secrets."""
    val = os.environ.get(key_name)
    if val:
        return val.strip()
    env_path = REPO_ROOT / "backend" / ".env"
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == key_name:
                return v.strip().strip('"').strip("'")
    return None


class BiotechFDAPredictor:
    """Loads persisted calibrated models + historical sponsor/openFDA indices for live scoring."""

    def __init__(self, artifacts_dir: Path = ARTIFACTS_DIR):
        self.artifacts_dir = Path(artifacts_dir)
        self.bundles: dict[str, dict[str, Any]] = {}
        for name in (
            "trial_completion",
            "phase3_fda_approval",
            "phase3_completed_fda",
            "phase2_advancement",
        ):
            p = self.artifacts_dir / f"{name}_model.joblib"
            if p.exists():
                self.bundles[name] = joblib.load(p)

        sp_path = self.artifacts_dir / "sponsor_history_index.json"
        self.sponsor_index: dict[str, dict[str, Any]] = (
            json.loads(sp_path.read_text()) if sp_path.exists() else {}
        )
        self.registry = load_openfda_registry(force_refresh=False)

        # Load cached historical parquet (if available) to count strictly prior trials for any drug
        pq_path = CACHE_DIR / "biotech_trials_processed.parquet"
        self._hist_df = pd.read_parquet(pq_path) if pq_path.exists() else None

    def fetch_live_study(self, nct_id: str) -> dict[str, Any]:
        """Fetch full live study JSON from ClinicalTrials.gov v2 API."""
        nct_clean = nct_id.strip().upper()
        r = requests.get(f"{CTGOV_BASE}/{nct_clean}", params={"format": "json"}, timeout=25)
        r.raise_for_status()
        return r.json()

    def search_active_trials(
        self,
        *,
        sponsor: str | None = None,
        condition: str | None = None,
        phase: str = "PHASE3",
        max_results: int = 10,
    ) -> list[dict[str, Any]]:
        """Search ClinicalTrials.gov v2 for active/upcoming industry Phase 2/3 trials."""
        terms = [
            "AREA[LeadSponsorClass]INDUSTRY",
            f"AREA[Phase]{phase}",
            "(AREA[InterventionType]DRUG OR AREA[InterventionType]BIOLOGICAL)",
            "AREA[StudyType]INTERVENTIONAL",
        ]
        params: dict[str, Any] = {
            "query.term": " AND ".join(terms),
            "filter.overallStatus": "RECRUITING,ACTIVE_NOT_RECRUITING,NOT_YET_RECRUITING",
            "pageSize": min(max_results, 50),
            "format": "json",
        }
        if sponsor:
            params["query.spons"] = sponsor
        if condition:
            params["query.cond"] = condition
        r = requests.get(CTGOV_BASE, params=params, timeout=25)
        r.raise_for_status()
        studies = r.json().get("studies", [])
        out = []
        for s in studies[:max_results]:
            rec = parse_study_record(s)
            out.append({
                "nct_id": rec["nct_id"],
                "brief_title": rec["brief_title"],
                "sponsor": rec["sponsor_raw"],
                "phase": rec["phase"],
                "status": rec["overall_status"],
                "start_date": str(rec["start_date"].date()) if pd.notna(rec["start_date"]) else None,
                "primary_completion_date": (
                    str(rec["primary_completion_date"].date())
                    if pd.notna(rec["primary_completion_date"])
                    else None
                ),
                "exp_drugs": rec["exp_drug_names"],
                "conditions": rec["conditions"],
            })
        return out

    def _enrich_record_with_causal_history(self, rec: dict[str, Any]) -> dict[str, Any]:
        """Attach strictly prior sponsor & drug track-record features for a live study."""
        ref_dt = rec["start_date"] if pd.notna(rec["start_date"]) else pd.Timestamp.now()
        sp = rec["sponsor_norm"]

        # Sponsor prior FDA approvals strictly before ref_dt
        ap_dates = self.registry["sponsor_orig_ap_dates"].get(sp, [])
        sp_fda = sum(1 for d in ap_dates if d < ref_dt)

        # Sponsor prior P2/P3 trials from cached historical index (or exact date filter if parquet present)
        sp_started = 0
        sp_resolved = 0
        sp_comp = 0
        sp_p3_res = 0
        sp_comp_rate = 0.72
        if self._hist_df is not None:
            sp_df = self._hist_df[self._hist_df["sponsor_norm"] == sp]
            sp_started = int((sp_df["start_date"] < ref_dt).sum())
            res_sub = sp_df[sp_df["effective_end_date"] < ref_dt]
            sp_resolved = int(len(res_sub))
            sp_comp = int(
                (
                    (res_sub["overall_status"] == "COMPLETED")
                    | (res_sub["stop_category"] == "STOPPED_EARLY_POSITIVE")
                ).sum()
            )
            sp_p3_res = int(res_sub["phase"].isin(["PHASE3", "PHASE2_PHASE3"]).sum())
            sp_comp_rate = (sp_comp + 5.0 * 0.72) / (sp_resolved + 5.0)
        elif sp in self.sponsor_index:
            si = self.sponsor_index[sp]
            sp_started = si["p23_started"]
            sp_resolved = si["p23_resolved"]
            sp_comp = si["p23_completed"]
            sp_p3_res = si["p3_resolved"]
            sp_comp_rate = si["completion_rate"]

        # Drug prior FDA approval status strictly before ref_dt
        drug_first_ap = self.registry["drug_first_orig_ap"]
        already_approved = False
        matched_app = None
        for k in rec["exp_drug_keys"]:
            m = drug_first_ap.get(k)
            if m is not None and m["approval_date"] <= ref_dt:
                already_approved = True
                matched_app = m
                break

        # Drug prior P2/P3 trials strictly before ref_dt
        dr_started = 0
        dr_comp = 0
        if self._hist_df is not None and rec["exp_drug_keys"]:
            key_set = set(rec["exp_drug_keys"])
            # Fast filter on sponsor first, fallback to global
            cand = self._hist_df[self._hist_df["start_date"] < ref_dt]
            # Check drug overlap using vectorized string match on canonical_drug or sponsor subset
            sp_cand = cand[cand["sponsor_norm"] == sp]
            for row in sp_cand.itertuples(index=False):
                if key_set & set(row.exp_drug_keys):
                    dr_started += 1
                    if pd.notna(row.effective_end_date) and row.effective_end_date < ref_dt and row.overall_status == "COMPLETED":
                        dr_comp += 1

        rec["is_vaccine"] = _is_vaccine_study(
            rec["brief_title"], rec["exp_drug_names"], rec["primary_purpose"], rec["conditions"]
        )
        rec["is_cber_modality"] = _is_cber_biologic(
            rec["brief_title"], rec["exp_drug_names"], rec["primary_purpose"], rec["conditions"]
        )
        rec["drug_already_approved_at_start"] = already_approved
        rec["prior_fda_match"] = matched_app
        rec["sponsor_prior_p23_started"] = sp_started
        rec["sponsor_prior_p23_resolved"] = sp_resolved
        rec["sponsor_prior_p23_completed"] = sp_comp
        rec["sponsor_prior_completion_rate"] = sp_comp_rate
        rec["sponsor_prior_p3_resolved"] = sp_p3_res
        rec["sponsor_prior_fda_approvals"] = sp_fda
        rec["drug_prior_p23_started"] = dr_started
        rec["drug_prior_p23_completed"] = dr_comp
        return rec

    def _compute_local_drivers(
        self,
        bundle: dict[str, Any],
        X_row: pd.DataFrame,
        pred_prob: float,
        top_k: int = 6,
    ) -> list[dict[str, Any]]:
        """
        Compute directional local feature drivers for a single prediction by
        perturbing the top globally important features to a neutral baseline (0 / NaN).
        """
        model = bundle["model"]
        feat_names = bundle["feature_names"]
        top_global = [item["feature"] for item in bundle.get("top_importances", [])[:25]]
        candidates = [f for f in top_global if f in feat_names]

        drivers = []
        for f in candidates:
            val = X_row.iloc[0][f]
            if pd.isna(val):
                continue
            X_pert = X_row.copy()
            # Perturb binary or count feature to 0; continuous rate feature to neutral prior
            if f == "sponsor_prior_completion_rate":
                neutral = 0.72
            elif f in ("min_age_years", "max_age_years", "log_primary_timeframe_months", "log_elig_char_len", "log_elig_num_lines"):
                neutral = np.nan
            else:
                neutral = 0.0
            if not (pd.isna(neutral) and pd.isna(val)) and val == neutral:
                continue
            X_pert.iloc[0, X_pert.columns.get_loc(f)] = neutral
            p_pert = float(model.predict_proba(X_pert)[:, 1][0])
            delta = pred_prob - p_pert
            if abs(delta) >= 0.002:
                drivers.append({
                    "feature": f,
                    "value": round(float(val), 3),
                    "prob_impact": round(delta, 4),
                    "direction": "positive" if delta > 0 else "negative",
                })
        drivers.sort(key=lambda d: -abs(d["prob_impact"]))
        return drivers[:top_k]

    def score_trial(self, nct_id: str, *, completed_mode: bool = False) -> dict[str, Any]:
        """Fetch live trial by NCT ID and compute calibrated probabilities + feature drivers."""
        raw_study = self.fetch_live_study(nct_id)
        rec = parse_study_record(raw_study)
        rec = self._enrich_record_with_causal_history(rec)

        df_one = pd.DataFrame([rec])
        X_at_start, ta_ser = build_feature_matrix(df_one, include_post_completion=False)
        X_post_comp, _ = build_feature_matrix(df_one, include_post_completion=True)
        primary_ta = str(ta_ser.iloc[0])
        phase = rec["phase"]

        predictions: dict[str, Any] = {}

        def _run_bundle(key: str, X_src: pd.DataFrame) -> dict[str, Any]:
            b = self.bundles[key]
            fcols = b["feature_names"]
            X_in = X_src.reindex(columns=fcols)
            p = float(b["model"].predict_proba(X_in)[:, 1][0])
            ta_base = b["ta_base_rates_train"].get(primary_ta, b["global_base_rate_train"])
            cell_base = b["cell_base_rates_train"].get(f"{phase}__{primary_ta}", ta_base)
            drivers = self._compute_local_drivers(b, X_in, p, top_k=6)
            return {
                "probability": round(p, 4),
                "ta_phase_base_rate": round(float(cell_base), 4),
                "overall_base_rate": round(float(b["global_base_rate_train"]), 4),
                "lift_vs_ta_base": round(p - float(cell_base), 4),
                "champion_model": b["champion_name"],
                "top_drivers": drivers,
            }

        if "trial_completion" in self.bundles:
            predictions["trial_completion"] = _run_bundle("trial_completion", X_at_start)

        if phase in ("PHASE3", "PHASE2_PHASE3"):
            if "phase3_fda_approval" in self.bundles:
                predictions["phase3_fda_approval_5y"] = _run_bundle("phase3_fda_approval", X_at_start)
            if (completed_mode or rec["overall_status"] == "COMPLETED") and "phase3_completed_fda" in self.bundles:
                predictions["phase3_completed_fda_3y"] = _run_bundle("phase3_completed_fda", X_post_comp)
        elif phase == "PHASE2" and "phase2_advancement" in self.bundles:
            predictions["phase2_advancement_4y"] = _run_bundle("phase2_advancement", X_at_start)

        # Scope & risk caveats
        caveats: list[str] = []
        if rec["is_cber_modality"]:
            caveats.append(
                "CBER-regulated modality (vaccine, gene/cell therapy, or blood factor): "
                "openFDA CDER drugsfda.json does not index CBER BLAs; treat Target B FDA odds as out-of-scope."
            )
        if rec["drug_already_approved_at_start"]:
            prior_app = rec["prior_fda_match"]
            caveats.append(
                f"Label expansion / already-approved drug (prior FDA {prior_app['app_num']} on "
                f"{str(prior_app['approval_date'].date())}): Target B models novel first-time NDA/BLA approvals; "
                "supplemental indications generally carry higher approval odds than novel NMEs."
            )
        if not rec["has_us_site"] and rec["is_fda_regulated_drug"] is not True:
            caveats.append("No US sites or FDA-regulated flag detected; ex-US-only trial may not target US FDA.")

        # Choose flagship headline probability for investing comparison
        if phase in ("PHASE3", "PHASE2_PHASE3"):
            primary_target = (
                "phase3_completed_fda_3y"
                if "phase3_completed_fda_3y" in predictions
                else "phase3_fda_approval_5y"
            )
        elif phase == "PHASE2":
            primary_target = "phase2_advancement_4y"
        else:
            primary_target = "trial_completion"

        return {
            "nct_id": rec["nct_id"],
            "brief_title": rec["brief_title"],
            "sponsor": rec["sponsor_raw"],
            "sponsor_norm": rec["sponsor_norm"],
            "phase": phase,
            "status": rec["overall_status"],
            "start_date": str(rec["start_date"].date()) if pd.notna(rec["start_date"]) else None,
            "primary_completion_date": (
                str(rec["primary_completion_date"].date())
                if pd.notna(rec["primary_completion_date"])
                else None
            ),
            "therapeutic_area": primary_ta,
            "conditions": rec["conditions"][:4],
            "experimental_drugs": rec["exp_drug_names"][:4],
            "sponsor_track_record": {
                "prior_p23_started": rec["sponsor_prior_p23_started"],
                "prior_completion_rate": round(float(rec["sponsor_prior_completion_rate"]), 3),
                "prior_fda_approvals": rec["sponsor_prior_fda_approvals"],
                "drug_prior_p23_started": rec["drug_prior_p23_started"],
            },
            "primary_target": primary_target,
            "primary_probability": predictions[primary_target]["probability"],
            "predictions": predictions,
            "caveats": caveats,
        }


# ---------------------------------------------------------------------------
# Market-Implied Odds & Options Implied Move Comparison Helpers
# ---------------------------------------------------------------------------

def resolve_ticker_to_company(ticker: str) -> dict[str, Any]:
    """Resolve a stock ticker to company name & market cap via FMP (if key configured)."""
    api_key = _load_env_key("FMP_API_KEY")
    sym = ticker.upper().strip()
    if not api_key:
        return {"ticker": sym, "company_name": sym, "error": "FMP_API_KEY not configured"}
    try:
        r = requests.get(
            f"https://financialmodelingprep.com/stable/profile",
            params={"symbol": sym, "apikey": api_key},
            timeout=15,
        )
        if r.status_code == 200:
            data = r.json()
            if isinstance(data, list) and data:
                p = data[0]
                return {
                    "ticker": sym,
                    "company_name": p.get("companyName") or sym,
                    "price": p.get("price"),
                    "market_cap_b": round((p.get("marketCap") or 0) / 1e9, 2),
                    "sector": p.get("sector"),
                    "industry": p.get("industry"),
                }
    except Exception as e:
        return {"ticker": sym, "company_name": sym, "error": str(e)}
    return {"ticker": sym, "company_name": sym}


def fetch_options_implied_move(ticker: str, target_dte: int = 60) -> dict[str, Any]:
    """
    Fetch live ATM call + put quotes from MarketData.app for the expiration
    closest to `target_dte` and compute the ATM straddle implied move.
    """
    token = _load_env_key("MARKETDATA_API_KEY")
    sym = ticker.upper().strip()
    if not token:
        return {"ticker": sym, "available": False, "error": "MARKETDATA_API_KEY not configured"}

    try:
        r = requests.get(
            f"https://api.marketdata.app/v1/options/chain/{sym}/",
            params={"dte": target_dte, "delta": ".35-.65"},
            headers={"Authorization": f"Bearer {token}"},
            timeout=20,
        )
        data = r.json()
        if data.get("s") != "ok":
            return {"ticker": sym, "available": False, "error": data.get("errmsg", "No options chain returned")}

        n = len(data.get("optionSymbol", []))
        if n == 0:
            return {"ticker": sym, "available": False, "error": "Empty options chain"}

        calls = []
        puts = []
        for i in range(n):
            rec = {k: (v[i] if isinstance(v, list) and i < len(v) else v) for k, v in data.items() if k != "s"}
            if rec.get("side") == "call":
                calls.append(rec)
            elif rec.get("side") == "put":
                puts.append(rec)

        if not calls or not puts:
            return {"ticker": sym, "available": False, "error": "Missing call or put side"}

        spot = float(calls[0].get("underlyingPrice") or 0)
        if spot <= 0:
            return {"ticker": sym, "available": False, "error": "Invalid underlying price"}

        # Match ATM strike closest to spot across both calls and puts
        put_by_strike = {float(p["strike"]): p for p in puts if p.get("strike") is not None}
        paired = []
        for c in calls:
            st = float(c["strike"])
            if st in put_by_strike:
                paired.append((abs(st - spot), st, c, put_by_strike[st]))
        if not paired:
            # Fallback to nearest delta 0.50 call and -0.50 put separately
            atm_c = min(calls, key=lambda x: abs(float(x.get("strike") or 0) - spot))
            atm_p = min(puts, key=lambda x: abs(float(x.get("strike") or 0) - spot))
            atm_strike = float(atm_c["strike"])
        else:
            paired.sort(key=lambda t: t[0])
            _, atm_strike, atm_c, atm_p = paired[0]

        def _mid(opt: dict) -> float | None:
            if opt.get("mid") is not None and float(opt["mid"]) > 0:
                return float(opt["mid"])
            b, a = opt.get("bid"), opt.get("ask")
            if b is not None and a is not None and (float(b) + float(a)) > 0:
                return 0.5 * (float(b) + float(a))
            if opt.get("last") is not None and float(opt["last"]) > 0:
                return float(opt["last"])
            return None

        c_mid = _mid(atm_c)
        p_mid = _mid(atm_p)
        if c_mid is None or p_mid is None:
            return {"ticker": sym, "available": False, "error": "No valid ATM option mids"}

        straddle = c_mid + p_mid
        straddle_pct = straddle / spot
        # Standard market-maker 1-SD move approximation (~0.85 * ATM straddle)
        implied_move_pct = 0.85 * straddle_pct
        iv_vals = [float(x["iv"]) for x in (atm_c, atm_p) if x.get("iv") is not None]
        atm_iv = float(np.mean(iv_vals)) if iv_vals else None
        exp_epoch = atm_c.get("expiration")
        exp_date = (
            datetime.fromtimestamp(int(exp_epoch), tz=timezone.utc).strftime("%Y-%m-%d")
            if exp_epoch
            else None
        )

        return {
            "ticker": sym,
            "available": True,
            "underlying_price": round(spot, 2),
            "expiration_date": exp_date,
            "dte": int(atm_c.get("dte") or target_dte),
            "atm_strike": atm_strike,
            "atm_call_mid": round(c_mid, 2),
            "atm_put_mid": round(p_mid, 2),
            "atm_straddle_pct": round(straddle_pct, 4),
            "implied_move_pct": round(implied_move_pct, 4),
            "atm_iv": round(atm_iv, 4) if atm_iv is not None else None,
        }
    except Exception as e:
        return {"ticker": sym, "available": False, "error": str(e)}


def compute_market_edge(
    model_prob: float,
    *,
    kalshi_yes_price: float | None = None,
    options_info: dict[str, Any] | None = None,
    upside_pct: float | None = None,
    downside_pct: float | None = None,
) -> dict[str, Any]:
    """
    Compare calibrated model probability against market-implied odds from
    either a Kalshi binary contract OR an equity options straddle payoff ratio.
    """
    out: dict[str, Any] = {"model_prob": round(float(model_prob), 4)}

    if kalshi_yes_price is not None:
        mp = float(np.clip(kalshi_yes_price, 0.01, 0.99))
        edge = model_prob - mp
        # Binary contract EV: buy YES at mp -> pays 1 if win, 0 if lose
        ev_yes_per_dollar = edge
        roi_yes = edge / mp
        # Buy NO at (1 - mp) -> pays 1 if lose
        ev_no_per_dollar = -edge
        roi_no = (-edge) / (1.0 - mp)
        if edge > 0:
            side = "YES"
            full_kelly = edge / (1.0 - mp)
        else:
            side = "NO"
            full_kelly = (-edge) / mp
        out["kalshi_comparison"] = {
            "market_implied_prob": round(mp, 4),
            "prob_edge": round(edge, 4),
            "preferred_side": side if abs(edge) >= 0.03 else "NO_TRADE (edge < 3pp)",
            "ev_yes_per_dollar": round(ev_yes_per_dollar, 4),
            "roi_yes_pct": round(roi_yes * 100.0, 2),
            "ev_no_per_dollar": round(ev_no_per_dollar, 4),
            "roi_no_pct": round(roi_no * 100.0, 2),
            "quarter_kelly_fraction": round(min(0.25 * max(0.0, full_kelly), 0.15), 4),
        }

    if options_info and options_info.get("available"):
        imp_move = float(options_info["implied_move_pct"])
        # If user doesn't specify custom upside/downside, use asymmetric biotech catalyst heuristic
        # centered around the options-implied move (e.g. +1.2x implied move on pass, -0.9x on fail,
        # capped at -85% downside). Clearly labeled as parametric assumption!
        u = float(upside_pct) if upside_pct is not None else round(imp_move * 1.25, 4)
        d = float(downside_pct) if downside_pct is not None else round(min(0.85, imp_move * 0.90), 4)
        # Risk-neutral no-arbitrage implied success prob: p*U - (1-p)*D = 0 => p = D / (U + D)
        mkt_p = d / (u + d) if (u + d) > 0 else 0.5
        ev_stock = model_prob * u - (1.0 - model_prob) * d
        out["options_comparison"] = {
            "ticker": options_info["ticker"],
            "underlying_price": options_info["underlying_price"],
            "expiration_date": options_info["expiration_date"],
            "dte": options_info["dte"],
            "atm_iv": options_info["atm_iv"],
            "atm_straddle_pct": options_info["atm_straddle_pct"],
            "options_implied_move_pct": imp_move,
            "assumed_upside_pct": u,
            "assumed_downside_pct": d,
            "risk_neutral_implied_prob": round(mkt_p, 4),
            "prob_gap_vs_market": round(model_prob - mkt_p, 4),
            "expected_stock_return_pct": round(ev_stock * 100.0, 2),
        }

    return out


def run_live_demo(tickers: list[str] | None = None) -> list[dict[str, Any]]:
    """
    End-to-end live test on real active/upcoming Phase 3 biotech trials from
    ClinicalTrials.gov + live MarketData.app options implied moves!
    """
    predictor = BiotechFDAPredictor()
    if tickers is None:
        tickers = ["VKTX", "RYTM", "ALNY", "NBIX", "INCY"]

    demo_results = []
    for sym in tickers:
        prof = resolve_ticker_to_company(sym)
        comp_name = prof.get("company_name") or sym
        # Search ClinicalTrials.gov using clean short company stem
        stem = normalize_sponsor(comp_name)
        trials = predictor.search_active_trials(sponsor=stem, phase="PHASE3", max_results=8)
        if not trials:
            trials = predictor.search_active_trials(sponsor=comp_name.split()[0], phase="PHASE3", max_results=8)
        # Prefer novel / non-extension active trials
        chosen = None
        for t in trials:
            if "extension" not in (t["brief_title"] or "").lower():
                chosen = t
                break
        if chosen is None and trials:
            chosen = trials[0]
        if chosen is None:
            continue

        scored = predictor.score_trial(chosen["nct_id"])
        opts = fetch_options_implied_move(sym, target_dte=60)
        # Also illustrate Kalshi comparison at an example 35c YES contract
        edge = compute_market_edge(
            scored["primary_probability"],
            kalshi_yes_price=0.35,
            options_info=opts,
        )
        scored["ticker_info"] = prof
        scored["market_edge"] = edge
        demo_results.append(scored)

    return demo_results


def main() -> None:
    parser = argparse.ArgumentParser(description="Engine 2: Live Biotech Clinical Trial & FDA Odds Scorer")
    parser.add_argument("--nct", type=str, help="ClinicalTrials.gov NCT ID to score (e.g., NCT05895812)")
    parser.add_argument("--ticker", type=str, help="Optional stock ticker for live options implied move")
    parser.add_argument("--kalshi-price", type=float, help="Optional Kalshi YES price in (0, 1)")
    parser.add_argument("--upside", type=float, help="Optional stock upside move fraction (e.g. 0.45)")
    parser.add_argument("--downside", type=float, help="Optional stock downside move fraction (e.g. 0.50)")
    parser.add_argument("--completed", action="store_true", help="Use post-completion Phase 3 -> FDA model")
    parser.add_argument("--demo", action="store_true", help="Run end-to-end live demo on 5 active Phase 3 biotechs")
    args = parser.parse_args()

    if args.demo:
        results = run_live_demo()
        out_path = REPO_ROOT / "research" / "biotech_fda" / "live_demo_predictions.json"
        out_path.write_text(json.dumps(results, indent=2))
        print(f"Scored {len(results)} live active Phase 3 biotech trials (saved to {out_path}):\n")
        for r in results:
            sym = r["ticker_info"]["ticker"]
            p_fda = r["primary_probability"]
            ta_base = r["predictions"][r["primary_target"]]["ta_phase_base_rate"]
            p_comp = r["predictions"]["trial_completion"]["probability"]
            opt = r["market_edge"].get("options_comparison", {})
            imp_str = (
                f"spot=${opt['underlying_price']}, {opt['dte']}d straddle={opt['atm_straddle_pct']*100:.1f}%, "
                f"IV={opt['atm_iv']*100:.0f}%, implied_p={opt['risk_neutral_implied_prob']:.2f}, "
                f"EV={opt['expected_stock_return_pct']:+.1f}%"
                if opt
                else "options unavailable"
            )
            print(
                f"[{sym}] {r['nct_id']} | {r['sponsor']} | TA={r['therapeutic_area']} | "
                f"Drugs={r['experimental_drugs'][:2]}\n"
                f"  Title: {r['brief_title'][:95]}\n"
                f"  P(Complete)={p_comp:.1%} | P(FDA Approval 5y)={p_fda:.1%} "
                f"(vs TA Base={ta_base:.1%}, lift={p_fda - ta_base:+.1%})\n"
                f"  Options: {imp_str}\n"
                f"  Top Drivers: {[(d['feature'], d['prob_impact']) for d in r['predictions'][r['primary_target']]['top_drivers'][:4]]}\n"
                f"  Caveats: {r['caveats']}\n"
            )
        return

    if not args.nct:
        parser.error("Provide --nct NCT... or --demo")

    predictor = BiotechFDAPredictor()
    res = predictor.score_trial(args.nct, completed_mode=args.completed)
    opts = fetch_options_implied_move(args.ticker) if args.ticker else None
    if opts or args.kalshi_price is not None:
        res["market_edge"] = compute_market_edge(
            res["primary_probability"],
            kalshi_yes_price=args.kalshi_price,
            options_info=opts,
            upside_pct=args.upside,
            downside_pct=args.downside,
        )
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
