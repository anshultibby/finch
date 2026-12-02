"""Public Audited Scorecard generator compatible with backend/services/trade_ideas.py.

Converts walk-forward out-of-sample trades (or live scored Idea objects) into a
transparent, auditable public track-record payload matching Finch's exact
`Idea` / `IdeaScorecard` / `IdeaList` schemas, plus equity curve vs SPY and
segmented breakdowns.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from .config import (
    DEFAULT_SLIPPAGE_BPS,
    OOS_PREDICTIONS_PATH,
    SCORECARD_JSON_PATH,
    TRADE_HORIZON_DAYS,
)

try:
    from schemas.trade_ideas import Idea, IdeaList, IdeaScorecard
    _HAS_SCHEMAS = True
except Exception:
    _HAS_SCHEMAS = False


def _deterministic_id(symbol: str, rx_date: str, strategy: str) -> str:
    raw = f"{strategy}:{symbol}:{rx_date}".encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:12]


def _liquidity_bucket(dollar_vol_20d: float) -> str:
    if dollar_vol_20d < 25e6:
        return "small_liquid_2m_25m"
    if dollar_vol_20d < 150e6:
        return "mid_liquid_25m_150m"
    return "large_mega_150m_plus"


def _conviction_from_prob(p_alpha: float, p_target: float) -> int:
    score = 0.5 * p_alpha + 0.5 * min(p_target / 0.50, 1.0)
    if score >= 0.72:
        return 5
    if score >= 0.64:
        return 4
    if score >= 0.56:
        return 3
    if score >= 0.48:
        return 2
    return 1


def _compute_scorecard_dict(ideas: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Mirror backend/services/trade_ideas.py::_scorecard exactly."""
    done = [i for i in ideas if i["outcome"] != "pending"]
    wins = [i for i in done if i["outcome"] == "target"]
    losses = [i for i in done if i["outcome"] == "stop"]
    expired = [i for i in done if i["outcome"] == "expired"]

    rets = [i["return_pct"] for i in done if i.get("return_pct") is not None]
    alphas = [
        round(i["return_pct"] - i["benchmark_return_pct"], 4)
        for i in done
        if i.get("return_pct") is not None and i.get("benchmark_return_pct") is not None
    ]
    rs = [i["r_multiple"] for i in done if i.get("r_multiple") is not None]

    return {
        "total": len(ideas),
        "open": sum(1 for i in ideas if i["outcome"] == "pending"),
        "scored": len(done),
        "wins": len(wins),
        "losses": len(losses),
        "expired": len(expired),
        "hit_rate": round(len(wins) / len(done), 4) if done else None,
        "positive_alpha_rate": round(sum(1 for a in alphas if a > 0) / len(alphas), 4) if alphas else None,
        "avg_return_pct": round(float(np.mean(rets)), 3) if rets else None,
        "avg_alpha_pct": round(float(np.mean(alphas)), 3) if alphas else None,
        "median_alpha_pct": round(float(np.median(alphas)), 3) if alphas else None,
        "avg_r_multiple": round(float(np.mean(rs)), 3) if rs else None,
    }


def _build_weekly_equity_curve(df: pd.DataFrame, slippage_bps: float) -> List[Dict[str, Any]]:
    """Build equal-weight weekly compounded equity curve vs SPY benchmark."""
    if df.empty:
        return []
    slip = slippage_bps / 100.0
    tmp = df[["rx_date", "trade_ret_pct", "trade_spy_pct"]].copy()
    tmp["rx_dt"] = pd.to_datetime(tmp["rx_date"])
    tmp["week_end"] = tmp["rx_dt"].dt.to_period("W").apply(lambda p: p.end_time.strftime("%Y-%m-%d"))
    tmp["net_ret"] = tmp["trade_ret_pct"] - slip

    weekly = tmp.groupby("week_end", sort=True).agg(
        strat_ret_pct=("net_ret", "mean"),
        spy_ret_pct=("trade_spy_pct", "mean"),
        trades=("net_ret", "size"),
    ).reset_index()

    strat_eq = 100.0
    spy_eq = 100.0
    alpha_eq = 100.0
    peak_strat = 100.0
    curve = []
    for _, row in weekly.iterrows():
        s_r = float(row["strat_ret_pct"])
        b_r = float(row["spy_ret_pct"])
        a_r = s_r - b_r
        strat_eq *= (1.0 + s_r / 100.0)
        spy_eq *= (1.0 + b_r / 100.0)
        alpha_eq *= (1.0 + a_r / 100.0)
        peak_strat = max(peak_strat, strat_eq)
        dd = (strat_eq / peak_strat - 1.0) * 100.0
        curve.append({
            "week_end": row["week_end"],
            "trades": int(row["trades"]),
            "weekly_ret_pct": round(s_r, 3),
            "weekly_spy_pct": round(b_r, 3),
            "weekly_alpha_pct": round(a_r, 3),
            "strategy_index": round(strat_eq, 2),
            "spy_index": round(spy_eq, 2),
            "excess_index": round(alpha_eq, 2),
            "drawdown_pct": round(dd, 2),
        })
    return curve


def rows_to_trade_ideas(
    df: pd.DataFrame,
    *,
    strategy_name: str = "catalyst_drift_v1",
    slippage_bps: float = DEFAULT_SLIPPAGE_BPS,
    user_id: str = "finch_public_audit",
) -> List[Dict[str, Any]]:
    """Convert scored OOS rows into Finch `Idea`-compatible dicts (schema-validated if available)."""
    slip = slippage_bps / 100.0
    ideas: List[Dict[str, Any]] = []

    for _, row in df.iterrows():
        eps_surp = float(row["eps_surprise_pct"])
        rev_surp = row.get("rev_surprise_pct")
        rev_txt = f", Rev {rev_surp:+.1f}%" if pd.notna(rev_surp) else ""
        cat_type = "earnings_beat" if eps_surp >= 0 else "earnings_miss"

        entry = float(row["entry_price_close0"])
        stop = float(row["stop_close0"])
        target = float(row["target_close0"])
        ret_net = round(float(row["trade_ret_pct"]) - slip, 3)
        bench_ret = round(float(row["trade_spy_pct"]), 3)
        risk_pct = max((entry - stop) / entry * 100.0, 0.5)
        r_net = round(float(row["trade_r_multiple"]) - slip / risk_pct, 3)

        p_alpha = float(row.get("p_hgb_alpha", 0.5))
        p_target = float(row.get("p_hgb_target", 0.3))
        conv = _conviction_from_prob(p_alpha, p_target)

        created_iso = f"{row['rx_date']}T20:00:00+00:00"
        scored_iso = f"{row['trade_exit_date']}T20:00:00+00:00"

        idea_dict = {
            "id": _deterministic_id(str(row["symbol"]), str(row["rx_date"]), strategy_name),
            "user_id": user_id,
            "created_at": created_iso,
            "symbol": str(row["symbol"]),
            "direction": "long",
            "catalyst_type": cat_type,
            "catalyst_summary": (
                f"Q earnings ({str(row['timing']).upper()}): EPS {eps_surp:+.1f}%{rev_txt}; "
                f"Day-0 {float(row['day0_return_pct']):+.1f}% on {float(row['rvol']):.1f}x RVOL"
            ),
            "thesis": (
                f"Calibrated PEAD model P(alpha>0)={p_alpha:.1%}, P(hit +2R)={p_target:.1%}, "
                f"52w high dist={float(row['dist_52w_high_pct']):+.1f}%, beat_streak={int(row['beat_streak'])}."
            ),
            "bear_case": (
                f"Post-earnings reversal or macro beta drag; ATR14={float(row['atr14_pct']):.1f}% "
                f"(stop at -1.5x ATR = ${stop:.2f})."
            ),
            "sources": [{"title": "FMP Earnings Calendar & Daily OHLCV", "url": "https://financialmodelingprep.com"}],
            "entry_ref": round(entry, 4),
            "stop": round(stop, 4),
            "target": round(target, 4),
            "horizon_days": TRADE_HORIZON_DAYS,
            "conviction": conv,
            "status": "approved",
            "execution_mode": "auto",
            "decided_at": created_iso,
            "outcome": str(row["trade_outcome"]),
            "scored_at": scored_iso,
            "exit_price": round(float(row["trade_exit_price"]), 4),
            "return_pct": ret_net,
            "benchmark_return_pct": bench_ret,
            "r_multiple": r_net,
            # Extra audit metadata (stripped when instantiating strict Idea DTO)
            "_audit": {
                "rx_date": str(row["rx_date"]),
                "exit_date": str(row["trade_exit_date"]),
                "hold_days": int(row["trade_hold_days"]),
                "p_alpha_pos": round(p_alpha, 4),
                "p_hit_target": round(p_target, 4),
                "liquidity_bucket": _liquidity_bucket(float(row["dollar_vol_20d"])),
                "year": int(pd.to_datetime(row["rx_date"]).year),
                "alpha_pct": round(ret_net - bench_ret, 3),
                "slippage_bps": slippage_bps,
            },
        }
        ideas.append(idea_dict)
    return ideas


def validate_against_finch_schemas(ideas: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Validate generated ideas against backend/schemas/trade_ideas.py Pydantic models."""
    if not _HAS_SCHEMAS:
        return None
    dto_list = []
    for item in ideas:
        clean = {k: v for k, v in item.items() if k != "_audit"}
        dto_list.append(Idea(**clean))

    done = [i for i in dto_list if i.outcome != "pending"]
    wins = [i for i in done if i.outcome == "target"]
    losses = [i for i in done if i.outcome == "stop"]
    alphas = [i.alpha_pct for i in done if i.alpha_pct is not None]
    rets = [i.return_pct for i in done if i.return_pct is not None]
    rs = [i.r_multiple for i in done if i.r_multiple is not None]

    sc = IdeaScorecard(
        total=len(dto_list),
        open=sum(1 for i in dto_list if i.outcome == "pending"),
        scored=len(done),
        wins=len(wins),
        losses=len(losses),
        hit_rate=round(len(wins) / len(done), 3) if done else None,
        avg_return_pct=round(sum(rets) / len(rets), 3) if rets else None,
        avg_alpha_pct=round(sum(alphas) / len(alphas), 3) if alphas else None,
        avg_r_multiple=round(sum(rs) / len(rs), 3) if rs else None,
    )
    by_cat: Dict[str, IdeaScorecard] = {}
    for kind in sorted({i.catalyst_type for i in dto_list}):
        sub = [i for i in dto_list if i.catalyst_type == kind]
        s_done = [i for i in sub if i.outcome != "pending"]
        s_wins = [i for i in s_done if i.outcome == "target"]
        s_losses = [i for i in s_done if i.outcome == "stop"]
        s_alphas = [i.alpha_pct for i in s_done if i.alpha_pct is not None]
        s_rets = [i.return_pct for i in s_done if i.return_pct is not None]
        s_rs = [i.r_multiple for i in s_done if i.r_multiple is not None]
        by_cat[kind] = IdeaScorecard(
            total=len(sub),
            open=sum(1 for i in sub if i.outcome == "pending"),
            scored=len(s_done),
            wins=len(s_wins),
            losses=len(s_losses),
            hit_rate=round(len(s_wins) / len(s_done), 3) if s_done else None,
            avg_return_pct=round(sum(s_rets) / len(s_rets), 3) if s_rets else None,
            avg_alpha_pct=round(sum(s_alphas) / len(s_alphas), 3) if s_alphas else None,
            avg_r_multiple=round(sum(s_rs) / len(s_rs), 3) if s_rs else None,
        )

    idea_list = IdeaList(ideas=dto_list[:50], scorecard=sc, by_catalyst=by_cat)
    return {
        "schema_validated": True,
        "scorecard": idea_list.scorecard.model_dump(),
        "by_catalyst": {k: v.model_dump() for k, v in idea_list.by_catalyst.items()},
    }


def generate_public_scorecard(
    oos_df: Optional[pd.DataFrame] = None,
    *,
    strategy_col: str = "hgb_target_top10",
    require_eps_beat: bool = False,
    slippage_bps: float = DEFAULT_SLIPPAGE_BPS,
    save_path: Optional[Any] = SCORECARD_JSON_PATH,
) -> Dict[str, Any]:
    """Generate the complete public audited scorecard payload from OOS trades."""
    if oos_df is None:
        oos_df = pd.read_parquet(OOS_PREDICTIONS_PATH)

    mask = oos_df[strategy_col] == 1
    if require_eps_beat:
        mask = mask & (oos_df["eps_surprise_pct"] > 0.0)
    sub = oos_df.loc[mask].sort_values(["rx_date", "symbol"]).reset_index(drop=True)

    ideas = rows_to_trade_ideas(sub, strategy_name=strategy_col, slippage_bps=slippage_bps)
    schema_check = validate_against_finch_schemas(ideas)

    by_catalyst: Dict[str, Dict[str, Any]] = {}
    for kind in sorted({i["catalyst_type"] for i in ideas}):
        by_catalyst[kind] = _compute_scorecard_dict([i for i in ideas if i["catalyst_type"] == kind])

    by_liquidity: Dict[str, Dict[str, Any]] = {}
    for bucket in sorted({i["_audit"]["liquidity_bucket"] for i in ideas}):
        by_liquidity[bucket] = _compute_scorecard_dict([i for i in ideas if i["_audit"]["liquidity_bucket"] == bucket])

    by_year: Dict[str, Dict[str, Any]] = {}
    for yr in sorted({i["_audit"]["year"] for i in ideas}):
        by_year[str(yr)] = _compute_scorecard_dict([i for i in ideas if i["_audit"]["year"] == yr])

    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "strategy": strategy_col,
        "require_eps_beat": require_eps_beat,
        "scoring_rules": {
            "mode": "pessimistic_stop_before_target",
            "benchmark": "SPY",
            "stop_atr_mult": 1.5,
            "target_atr_mult": 3.0,
            "horizon_trading_days": TRADE_HORIZON_DAYS,
            "round_trip_slippage_bps": slippage_bps,
        },
        "window": {
            "start_date": str(sub["rx_date"].min()) if not sub.empty else None,
            "end_date": str(sub["rx_date"].max()) if not sub.empty else None,
        },
        "scorecard": _compute_scorecard_dict(ideas),
        "by_catalyst": by_catalyst,
        "by_liquidity": by_liquidity,
        "by_year": by_year,
        "equity_curve_weekly": _build_weekly_equity_curve(sub, slippage_bps=slippage_bps),
        "finch_schema_validation": schema_check,
        # Include most recent 50 audited trades in full Finch Idea shape
        "recent_ideas": ideas[-50:][::-1],
    }

    if save_path is not None:
        save_path.parent.mkdir(parents=True, exist_ok=True)
        with save_path.open("w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        print(f"[scorecard] wrote public audited scorecard ({len(ideas)} trades) to {save_path}")
    return payload


if __name__ == "__main__":
    sc = generate_public_scorecard()
    print("[scorecard] summary:", json.dumps(sc["scorecard"], indent=2))
    print("[scorecard] schema validated:", bool(sc["finch_schema_validation"]))
