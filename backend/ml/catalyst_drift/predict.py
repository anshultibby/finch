"""Live Catalyst / Post-Earnings Drift Scanner & Scorer.

Scans recent FMP earnings releases, computes the exact same strictly-observable
features used during walk-forward training, runs the persisted calibrated model
bundle, and outputs ranked trade setups ready for `backend/services/trade_ideas.py`.
"""
from __future__ import annotations

import json
import sys
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

import joblib
import numpy as np
import pandas as pd

from .config import (
    FEATURE_COLUMNS,
    MODEL_ARTIFACT_PATH,
    STOP_ATR_MULT,
    TARGET_ATR_MULT,
    TRADE_HORIZON_DAYS,
)
from .features import extract_event_features, parse_bars_arrays, safe_surprise_pct
from .fmp_client import FMPClient


def _load_bundle(path=MODEL_ARTIFACT_PATH) -> Dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"Model artifact not found at {path}. Run train.py first.")
    return joblib.load(path)


def _explain_features(feat: Dict[str, Any], bundle: Dict[str, Any], top_k: int = 4) -> List[Dict[str, Any]]:
    """Produce human-readable top feature drivers using stock-only standardized linear contributions."""
    stats_map = bundle.get("feature_stats", {})
    lr_pipe = bundle.get("logreg_trade") or bundle["logreg_alpha"]
    cols = bundle.get("stock_only_features") if "logreg_trade" in bundle else bundle["feature_columns"]
    coefs = lr_pipe.named_steps["clf"].coef_[0]

    drivers = []
    for col, coef in zip(cols, coefs):
        val = feat.get(col)
        if val is None or (isinstance(val, float) and not np.isfinite(val)):
            continue
        st = stats_map.get(col, {"mean": 0.0, "std": 1.0})
        z = (float(val) - st["mean"]) / max(st["std"], 1e-6)
        contrib = float(z * coef)
        drivers.append({
            "feature": col,
            "value": round(float(val), 3),
            "z_score": round(float(z), 2),
            "signed_contribution": round(contrib, 4),
            "direction": "bullish" if contrib >= 0 else "bearish",
        })
    drivers.sort(key=lambda d: -abs(d["signed_contribution"]))
    return drivers[:top_k]


def _conviction_level(p_target: float, p_trade: float, cal_ref: Dict[str, float], dollar_vol_20d: float) -> int:
    """Assign 1-5 conviction aligned with our validated OOS hierarchy (HGB-Target + capacity gap)."""
    in_top10_tgt = p_target >= cal_ref.get("p_target_q90", 0.31)
    in_top20_tgt = p_target >= cal_ref.get("p_target_q80", 0.28)
    in_top20_trd = p_trade >= cal_ref.get("p_trade_q80", 0.39)
    small_mid = dollar_vol_20d < 150e6
    if in_top10_tgt and small_mid:
        return 5
    if in_top10_tgt or (in_top20_tgt and in_top20_trd and small_mid):
        return 4
    if in_top20_tgt or in_top20_trd:
        return 3
    if p_target >= cal_ref.get("p_target_mean", 0.25):
        return 2
    return 1


def _fetch_prior_beat_history(client: FMPClient, symbol: str, before_date: str) -> tuple[int, Optional[float]]:
    """Fetch prior quarterly earnings surprises strictly before `before_date`."""
    try:
        rows = client.get(f"/historical/earning_calendar/{symbol}", {"limit": 12})
    except Exception:
        return 0, None
    if not isinstance(rows, list):
        return 0, None
    prior = [
        r for r in rows
        if r.get("date") and str(r["date"]) < before_date
        and r.get("eps") is not None and r.get("epsEstimated") is not None
    ]
    prior.sort(key=lambda x: x["date"], reverse=True)
    streak = 0
    last_surp: Optional[float] = None
    for idx, r in enumerate(prior):
        sp = safe_surprise_pct(r.get("eps"), r.get("epsEstimated"))
        if sp is None:
            break
        if idx == 0:
            last_surp = sp
        if sp > 0:
            streak += 1
        else:
            break
    return min(streak, 8), last_surp


def scan_live_earnings(
    *,
    days_back: int = 5,
    top_n: int = 15,
    only_beats: bool = True,
    as_of: Optional[str] = None,
) -> Dict[str, Any]:
    """Scan recent live FMP earnings and score every liquid event with the calibrated model."""
    bundle = _load_bundle()
    client = FMPClient(calls_per_second=3.5)

    end_dt = date.fromisoformat(as_of) if as_of else date.today()
    start_dt = end_dt - timedelta(days=max(days_back, 1))
    price_from = (end_dt - timedelta(days=420)).isoformat()
    price_to = end_dt.isoformat()

    raw_cal = client.earning_calendar(start_dt.isoformat(), end_dt.isoformat())
    # Filter clean US symbols with explicit BMO/AMC and reported + estimated EPS
    candidates: Dict[str, Dict[str, Any]] = {}
    for r in raw_cal:
        sym = str(r.get("symbol") or "").upper()
        if not sym or "." in sym or "-" in sym or not sym.isalpha() or len(sym) > 5:
            continue
        if len(sym) == 5 and sym[-1] in ("F", "Y", "W", "U", "R"):
            continue
        if r.get("eps") is None or r.get("epsEstimated") is None:
            continue
        t = str(r.get("time") or "").strip().lower()
        if t not in ("bmo", "amc"):
            continue
        sp = safe_surprise_pct(r.get("eps"), r.get("epsEstimated"))
        if sp is None:
            continue
        if only_beats and sp <= 0:
            continue
        # Keep most recent report per symbol
        prev = candidates.get(sym)
        if prev is None or str(r.get("date", "")) > str(prev.get("date", "")):
            candidates[sym] = r

    if not candidates:
        return {
            "as_of": end_dt.isoformat(),
            "window": [start_dt.isoformat(), end_dt.isoformat()],
            "raw_calendar_rows": len(raw_cal),
            "scored_count": 0,
            "candidates": [],
        }

    # Quick batch quote pre-filter so we only fetch 1-yr OHLCV for liquid US stocks
    qmap = client.quotes(list(candidates.keys()))
    liquid_syms = []
    for sym, q in qmap.items():
        price = float(q.get("price") or 0)
        avg_vol = float(q.get("avgVolume") or 0)
        if price >= 4.5 and avg_vol >= 180_000 and price * avg_vol >= 1_500_000:
            liquid_syms.append(sym)
    liquid_syms.sort()

    # Fetch SPY + liquid candidate OHLCV (single-symbol for full 420-day 52w-high window)
    all_syms = ["SPY"] + liquid_syms
    bars_map: Dict[str, Dict[str, Any]] = {}
    for sym in all_syms:
        try:
            hist = client.historical_prices(sym, price_from, price_to)
            arr = parse_bars_arrays(hist)
            if arr is not None:
                bars_map[sym] = arr
        except Exception:
            continue

    spy = bars_map.get("SPY")
    if spy is None:
        raise RuntimeError("Could not load SPY bars for live scan.")

    feats: List[Dict[str, Any]] = []
    for sym in liquid_syms:
        bars = bars_map.get(sym)
        if bars is None:
            continue
        ev = candidates[sym]
        streak, prior_surp = _fetch_prior_beat_history(client, sym, str(ev["date"]))
        f = extract_event_features(
            symbol=sym,
            announce_date=str(ev["date"]),
            timing=str(ev.get("time") or ""),
            eps=ev.get("eps"),
            eps_est=ev.get("epsEstimated"),
            rev=ev.get("revenue"),
            rev_est=ev.get("revenueEstimated"),
            beat_streak=streak,
            prior_eps_surprise_pct=prior_surp,
            bars=bars,
            spy=spy,
            enforce_liquidity=True,
        )
        if f is not None:
            feats.append(f)

    if not feats:
        return {
            "as_of": end_dt.isoformat(),
            "window": [start_dt.isoformat(), end_dt.isoformat()],
            "raw_calendar_rows": len(raw_cal),
            "liquid_pre_filtered": len(liquid_syms),
            "scored_count": 0,
            "candidates": [],
        }

    X = pd.DataFrame(feats)[bundle["feature_columns"]]
    X_stk = pd.DataFrame(feats)[bundle.get("stock_only_features", bundle["feature_columns"])]
    p_alpha = bundle["hgb_alpha"].predict_proba(X)[:, 1]
    p_target = bundle["hgb_target"].predict_proba(X)[:, 1]
    p_trade = bundle["hgb_trade"].predict_proba(X_stk)[:, 1] if "hgb_trade" in bundle else p_alpha
    p_lr = bundle["logreg_trade"].predict_proba(X_stk)[:, 1] if "logreg_trade" in bundle else bundle["logreg_alpha"].predict_proba(X)[:, 1]
    exp_alpha = bundle["hgb_reg_alpha10"].predict(X)

    cal_ref = bundle["calibration_ref"]
    comp = (
        0.5 * (p_trade - cal_ref.get("p_trade_mean", cal_ref["p_alpha_mean"])) / max(cal_ref.get("p_trade_std", cal_ref["p_alpha_std"]), 1e-6)
        + 0.5 * (p_target - cal_ref["p_target_mean"]) / max(cal_ref["p_target_std"], 1e-6)
    )

    ranked: List[Dict[str, Any]] = []
    for idx, f in enumerate(feats):
        entry = float(f["entry_price_close0"])
        atr = float(f["atr14_pre"])
        stop = round(entry - STOP_ATR_MULT * atr, 2)
        target = round(entry + TARGET_ATR_MULT * atr, 2)
        pa = float(p_alpha[idx])
        pt = float(p_target[idx])
        ptr = float(p_trade[idx])
        ea = float(exp_alpha[idx])
        cs = float(comp[idx])
        dv = float(f["dollar_vol_20d"])
        liq_tier = "Small-Liquid ($2M-$25M)" if dv < 25e6 else ("Mid-Liquid ($25M-$150M)" if dv < 150e6 else "Large/Mega (>$150M)")
        conv = _conviction_level(pt, ptr, cal_ref, dv)
        drivers = _explain_features(f, bundle, top_k=4)

        rev_txt = f", Rev {f['rev_surprise_pct']:+.1f}%" if np.isfinite(f["rev_surprise_pct"]) else ""
        idea_create = {
            "symbol": f["symbol"],
            "catalyst_type": "earnings_beat" if f["eps_surprise_pct"] >= 0 else "earnings_miss",
            "catalyst_summary": (
                f"Earnings ({f['timing'].upper()} {f['announce_date']}): EPS {f['eps_surprise_pct']:+.1f}%{rev_txt}; "
                f"Day-0 {f['day0_return_pct']:+.1f}% on {f['rvol']:.1f}x RVOL"
            ),
            "thesis": (
                f"Calibrated PEAD P(hit +2R target)={pt:.1%}, P(trade alpha>0)={ptr:.1%}, P(10d alpha>0)={pa:.1%}, "
                f"liquidity={liq_tier}. Top drivers: "
                + ", ".join(f"{d['feature']}={d['value']}" for d in drivers[:3])
            ),
            "bear_case": (
                f"Post-earnings reversal or macro beta drawdown; pre-event ATR14={f['atr14_pct']:.1f}% "
                f"places stop at ${stop:.2f} (-{STOP_ATR_MULT}x ATR). "
                + ("Large-cap names show minimal PEAD edge historically." if dv >= 150e6 else "Smaller-cap drift carries higher spread/gap risk.")
            ),
            "entry_ref": round(entry, 2),
            "stop": stop,
            "target": target,
            "direction": "long",
            "horizon_days": TRADE_HORIZON_DAYS,
            "conviction": conv,
            "sources": [{"title": "FMP Earnings Calendar & Daily OHLCV", "url": "https://financialmodelingprep.com"}],
        }

        ranked.append({
            "symbol": f["symbol"],
            "announce_date": f["announce_date"],
            "rx_date": f["rx_date"],
            "timing": f["timing"],
            "liquidity_tier": liq_tier,
            "p_hit_target": round(pt, 4),
            "p_trade_alpha_pos": round(ptr, 4),
            "p_alpha_pos": round(pa, 4),
            "p_logreg_trade": round(float(p_lr[idx]), 4),
            "expected_alpha_10d_pct": round(ea, 3),
            "composite_score": round(cs, 3),
            "passes_target_top10_cutoff": bool(pt >= cal_ref["p_target_q90"]),
            "passes_target_top20_cutoff": bool(pt >= cal_ref["p_target_q80"]),
            "passes_comp_top10_cutoff": bool(cs >= cal_ref["comp_q90"]),
            "conviction": conv,
            "levels": {
                "entry_ref": round(entry, 2),
                "stop": stop,
                "target": target,
                "atr14_pre": round(atr, 3),
                "atr14_pct": round(f["atr14_pct"], 2),
                "reward_risk": round((target - entry) / max(entry - stop, 1e-6), 2),
                "horizon_days": TRADE_HORIZON_DAYS,
            },
            "snapshot": {
                "eps_surprise_pct": round(f["eps_surprise_pct"], 1),
                "rev_surprise_pct": round(f["rev_surprise_pct"], 1) if np.isfinite(f["rev_surprise_pct"]) else None,
                "both_beat": bool(f["both_beat"]),
                "day0_gap_pct": round(f["day0_gap_pct"], 2),
                "day0_return_pct": round(f["day0_return_pct"], 2),
                "day0_intraday_fade": round(f["day0_intraday_fade"], 2),
                "rvol": round(f["rvol"], 2),
                "pre_earnings_ret_60d": round(f["pre_earnings_ret_60d"], 2),
                "dist_52w_high_pct": round(f["dist_52w_high_pct"], 2),
                "dollar_vol_20d_m": round(dv / 1e6, 1),
                "beat_streak": int(f["beat_streak"]),
            },
            "top_drivers": drivers,
            "idea_create_payload": idea_create,
        })

    ranked.sort(key=lambda x: (-x["p_hit_target"], -x["composite_score"]))
    return {
        "as_of": end_dt.isoformat(),
        "window": [start_dt.isoformat(), end_dt.isoformat()],
        "model_trained_at": bundle.get("trained_at"),
        "raw_calendar_rows": len(raw_cal),
        "liquid_pre_filtered": len(liquid_syms),
        "scored_count": len(ranked),
        "candidates": ranked[:top_n],
    }


if __name__ == "__main__":
    days = 7
    for arg in sys.argv[1:]:
        if arg.startswith("--days="):
            days = int(arg.split("=", 1)[1])
    res = scan_live_earnings(days_back=days, top_n=10)
    print(json.dumps(res, indent=2))
