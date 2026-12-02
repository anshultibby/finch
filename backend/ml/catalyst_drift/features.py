"""Shared feature engineering and pessimistic trade-outcome simulation.

Used identically by historical dataset construction and live scoring to guarantee
zero train/serve skew and zero lookahead bias.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from .config import (
    MAX_ABS_EPS_SURPRISE_PCT,
    MAX_ABS_REV_SURPRISE_PCT,
    MIN_ABS_EPS_ESTIMATE,
    MIN_ABS_REV_ESTIMATE,
    MIN_PRE_AVG_VOL_20D,
    MIN_PRE_DOLLAR_VOL_20D,
    MIN_PRE_PRICE,
    STOP_ATR_MULT,
    TARGET_ATR_MULT,
    TRADE_HORIZON_DAYS,
)


def safe_surprise_pct(
    actual: Optional[float],
    estimate: Optional[float],
    *,
    min_abs_estimate: float = MIN_ABS_EPS_ESTIMATE,
    max_abs_surprise: float = MAX_ABS_EPS_SURPRISE_PCT,
) -> Optional[float]:
    """Compute percentage surprise with strict hygiene matching screen.surprise_pct()."""
    if actual is None or estimate is None:
        return None
    try:
        act = float(actual)
        est = float(estimate)
    except (TypeError, ValueError):
        return None
    if not (np.isfinite(act) and np.isfinite(est)):
        return None
    if abs(est) < min_abs_estimate:
        return None
    pct = round((act - est) / abs(est) * 100.0, 2)
    return None if abs(pct) > max_abs_surprise else pct


def parse_bars_arrays(bars: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Convert raw FMP historical bars (newest-first or unsorted) into sorted arrays."""
    if not bars:
        return None
    # Sort ascending by ISO date string and deduplicate dates
    seen = set()
    cleaned = []
    for b in sorted(bars, key=lambda x: x.get("date", "")):
        dt = b.get("date")
        if not dt or dt in seen:
            continue
        try:
            o = float(b["open"])
            h = float(b["high"])
            l = float(b["low"])
            c = float(b["close"])
            v = float(b.get("volume") or 0.0)
        except (KeyError, TypeError, ValueError):
            continue
        if o <= 0 or h <= 0 or l <= 0 or c <= 0 or h < l:
            continue
        seen.add(dt)
        cleaned.append((dt, o, h, l, c, v))
    if len(cleaned) < 25:
        return None
    dates = [x[0] for x in cleaned]
    return {
        "dates": dates,
        "date_to_idx": {d: i for i, d in enumerate(dates)},
        "open": np.array([x[1] for x in cleaned], dtype=np.float64),
        "high": np.array([x[2] for x in cleaned], dtype=np.float64),
        "low": np.array([x[3] for x in cleaned], dtype=np.float64),
        "close": np.array([x[4] for x in cleaned], dtype=np.float64),
        "volume": np.array([x[5] for x in cleaned], dtype=np.float64),
    }


def _date_diff_days(d1: str, d2: str) -> int:
    return (date.fromisoformat(d2) - date.fromisoformat(d1)).days


def find_reaction_index(
    dates: List[str],
    announce_date: str,
    timing: str,
) -> Optional[int]:
    """Locate the first trading session reacting to an earnings release.

    - BMO (before market open): first trading day >= announce_date
    - AMC (after market close): first trading day > announce_date
    Returns None if timing is ambiguous or bar gap indicates stale/halted data.
    """
    t = (timing or "").strip().lower()
    if t == "bmo":
        idx = bisect_left(dates, announce_date)
    elif t == "amc":
        idx = bisect_right(dates, announce_date)
    else:
        return None

    if idx < 61 or idx >= len(dates):
        return None

    # Guard against trading halts or missing weeks around earnings
    if _date_diff_days(announce_date, dates[idx]) > 6:
        return None
    if _date_diff_days(dates[idx - 1], dates[idx]) > 7:
        return None
    return idx


def compute_atr14_pre(bars: Dict[str, Any], rx_idx: int) -> Optional[float]:
    """14-day average True Range strictly BEFORE the earnings reaction bar."""
    if rx_idx < 15:
        return None
    hi = bars["high"][rx_idx - 14 : rx_idx]
    lo = bars["low"][rx_idx - 14 : rx_idx]
    prev_c = bars["close"][rx_idx - 15 : rx_idx - 1]
    tr = np.maximum(hi - lo, np.maximum(np.abs(hi - prev_c), np.abs(lo - prev_c)))
    atr = float(np.mean(tr))
    return atr if (np.isfinite(atr) and atr > 0) else None


def compute_spy_regime(spy: Dict[str, Any], rx_date: str) -> Optional[Tuple[int, float, float]]:
    """Return (spy_rx_idx, spy_ret_20d_pct, spy_vol_20d_ann_pct) observable at rx_date close."""
    spy_idx = spy["date_to_idx"].get(rx_date)
    if spy_idx is None or spy_idx < 21:
        return None
    c = spy["close"]
    spy_ret_20d = (c[spy_idx] / c[spy_idx - 20] - 1.0) * 100.0
    daily_rets = c[spy_idx - 19 : spy_idx + 1] / c[spy_idx - 20 : spy_idx] - 1.0
    spy_vol_20d = float(np.std(daily_rets, ddof=1) * np.sqrt(252.0) * 100.0)
    return spy_idx, float(spy_ret_20d), spy_vol_20d


def extract_event_features(
    *,
    symbol: str,
    announce_date: str,
    timing: str,
    eps: Optional[float],
    eps_est: Optional[float],
    rev: Optional[float],
    rev_est: Optional[float],
    beat_streak: int,
    prior_eps_surprise_pct: Optional[float],
    bars: Dict[str, Any],
    spy: Dict[str, Any],
    enforce_liquidity: bool = True,
) -> Optional[Dict[str, Any]]:
    """Compute strictly observable features at the close of day-0 (reaction day).

    Returns None if the event fails hygiene, timing, or pre-event liquidity floors.
    """
    t = (timing or "").strip().lower()
    if t not in ("bmo", "amc"):
        return None

    eps_surp = safe_surprise_pct(
        eps, eps_est,
        min_abs_estimate=MIN_ABS_EPS_ESTIMATE,
        max_abs_surprise=MAX_ABS_EPS_SURPRISE_PCT,
    )
    if eps_surp is None:
        return None

    rev_surp = safe_surprise_pct(
        rev, rev_est,
        min_abs_estimate=MIN_ABS_REV_ESTIMATE,
        max_abs_surprise=MAX_ABS_REV_SURPRISE_PCT,
    )

    rx_idx = find_reaction_index(bars["dates"], announce_date, t)
    if rx_idx is None:
        return None

    rx_date = bars["dates"][rx_idx]
    spy_info = compute_spy_regime(spy, rx_date)
    if spy_info is None:
        return None
    spy_rx_idx, spy_ret_20d, spy_vol_20d = spy_info

    o0 = float(bars["open"][rx_idx])
    h0 = float(bars["high"][rx_idx])
    l0 = float(bars["low"][rx_idx])
    c0 = float(bars["close"][rx_idx])
    v0 = float(bars["volume"][rx_idx])
    c_prev = float(bars["close"][rx_idx - 1])

    # Pre-event liquidity strictly over [rx_idx - 20, rx_idx - 1]
    pre_vols = bars["volume"][rx_idx - 20 : rx_idx]
    pre_closes = bars["close"][rx_idx - 20 : rx_idx]
    avg_vol_20d = float(np.mean(pre_vols))
    dollar_vol_20d = float(np.mean(pre_vols * pre_closes))

    if enforce_liquidity:
        if c_prev < MIN_PRE_PRICE or c0 < MIN_PRE_PRICE:
            return None
        if avg_vol_20d < MIN_PRE_AVG_VOL_20D or dollar_vol_20d < MIN_PRE_DOLLAR_VOL_20D:
            return None
    if avg_vol_20d <= 0 or dollar_vol_20d <= 0 or v0 <= 0:
        return None

    atr14_pre = compute_atr14_pre(bars, rx_idx)
    if atr14_pre is None:
        return None
    atr14_pct = (atr14_pre / c_prev) * 100.0
    if atr14_pct <= 0.2 or atr14_pct > 25.0:
        return None

    # Day-0 reaction features (all observed at day-0 close)
    day0_gap_pct = (o0 / c_prev - 1.0) * 100.0
    day0_return_pct = (c0 / c_prev - 1.0) * 100.0
    day0_intraday_fade = (c0 / o0 - 1.0) * 100.0
    day0_close_in_range = (c0 - l0) / (h0 - l0) if h0 > l0 else 0.5
    day0_close_in_range = float(np.clip(day0_close_in_range, 0.0, 1.0))
    day0_return_atr = (c0 - c_prev) / atr14_pre
    day0_range_atr = (h0 - l0) / atr14_pre
    rvol = v0 / avg_vol_20d

    # Pre-earnings momentum strictly ending at rx_idx - 1
    pre_ret_5d = (c_prev / float(bars["close"][rx_idx - 6]) - 1.0) * 100.0
    pre_ret_20d = (c_prev / float(bars["close"][rx_idx - 21]) - 1.0) * 100.0
    pre_ret_60d = (c_prev / float(bars["close"][rx_idx - 61]) - 1.0) * 100.0

    # Proximity to 52-week high (strictly observable up through day-0 close)
    lo_52w = max(0, rx_idx - 252)
    high_52w = float(np.max(bars["high"][lo_52w : rx_idx + 1]))
    dist_52w_high_pct = (c0 / high_52w - 1.0) * 100.0 if high_52w > 0 else 0.0

    both_beat = 1 if (eps_surp > 0.0 and rev_surp is not None and rev_surp > 0.0) else 0

    return {
        "symbol": symbol,
        "announce_date": announce_date,
        "rx_date": rx_date,
        "rx_idx": rx_idx,
        "spy_rx_idx": spy_rx_idx,
        "timing": t,
        "is_amc": 1 if t == "amc" else 0,
        "eps": float(eps),
        "eps_est": float(eps_est),
        "eps_surprise_pct": float(eps_surp),
        "rev_surprise_pct": float(rev_surp) if rev_surp is not None else np.nan,
        "both_beat": int(both_beat),
        "entry_price_close0": c0,
        "pre_close": c_prev,
        "atr14_pre": float(atr14_pre),
        "atr14_pct": float(atr14_pct),
        "avg_vol_20d": float(avg_vol_20d),
        "dollar_vol_20d": float(dollar_vol_20d),
        "log_dollar_vol_20d": float(np.log10(dollar_vol_20d)),
        "rvol": float(rvol),
        "log_rvol": float(np.log1p(rvol)),
        "day0_gap_pct": float(day0_gap_pct),
        "day0_return_pct": float(day0_return_pct),
        "day0_intraday_fade": float(day0_intraday_fade),
        "day0_close_in_range": float(day0_close_in_range),
        "day0_return_atr": float(day0_return_atr),
        "day0_range_atr": float(day0_range_atr),
        "pre_earnings_ret_5d": float(pre_ret_5d),
        "pre_earnings_ret_20d": float(pre_ret_20d),
        "pre_earnings_ret_60d": float(pre_ret_60d),
        "dist_52w_high_pct": float(dist_52w_high_pct),
        "spy_ret_20d": float(spy_ret_20d),
        "spy_vol_20d": float(spy_vol_20d),
        "beat_streak": int(min(max(beat_streak, 0), 8)),
        "prior_eps_surprise_pct": float(prior_eps_surprise_pct) if prior_eps_surprise_pct is not None else np.nan,
    }


def _simulate_pessimistic_trade(
    *,
    entry_price: float,
    stop: float,
    target: float,
    bars: Dict[str, Any],
    spy: Dict[str, Any],
    start_bar_idx: int,
    end_bar_idx: int,
    spy_entry_price: float,
) -> Optional[Dict[str, Any]]:
    """Replay daily bars using Finch's exact pessimistic rules (stop before target).

    Also tracks a stricter gap-through stop fill (`min(stop, bar_open)`) so we can
    measure overnight gap slippage transparently.
    """
    risk = entry_price - stop
    if risk <= 0 or end_bar_idx >= len(bars["dates"]):
        return None

    outcome = "expired"
    exit_idx = end_bar_idx
    exit_price = float(bars["close"][end_bar_idx])
    exit_price_gap = exit_price

    for k in range(start_bar_idx, end_bar_idx + 1):
        hi = float(bars["high"][k])
        lo = float(bars["low"][k])
        op = float(bars["open"][k])
        hit_stop = lo <= stop
        hit_target = hi >= target
        if hit_stop:
            outcome = "stop"
            exit_idx = k
            exit_price = stop
            exit_price_gap = min(stop, op)
            break
        if hit_target:
            outcome = "target"
            exit_idx = k
            exit_price = target
            exit_price_gap = target
            break

    exit_date = bars["dates"][exit_idx]
    spy_exit_idx = spy["date_to_idx"].get(exit_date)
    if spy_exit_idx is None:
        return None
    spy_exit_price = float(spy["close"][spy_exit_idx])

    ret_pct = (exit_price / entry_price - 1.0) * 100.0
    ret_gap_pct = (exit_price_gap / entry_price - 1.0) * 100.0
    spy_ret_pct = (spy_exit_price / spy_entry_price - 1.0) * 100.0
    alpha_pct = ret_pct - spy_ret_pct
    alpha_gap_pct = ret_gap_pct - spy_ret_pct
    r_mult = (exit_price - entry_price) / risk
    r_mult_gap = (exit_price_gap - entry_price) / risk

    return {
        "outcome": outcome,
        "exit_date": exit_date,
        "hold_days": int(exit_idx - start_bar_idx + 1),
        "exit_price": float(exit_price),
        "ret_pct": float(ret_pct),
        "ret_gap_pct": float(ret_gap_pct),
        "spy_ret_pct": float(spy_ret_pct),
        "alpha_pct": float(alpha_pct),
        "alpha_gap_pct": float(alpha_gap_pct),
        "r_multiple": float(r_mult),
        "r_multiple_gap": float(r_mult_gap),
    }


def compute_forward_outcomes(
    feat: Dict[str, Any],
    bars: Dict[str, Any],
    spy: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """Compute exact fixed-horizon and pessimistic stop/target outcomes strictly after entry.

    Computes BOTH:
      1. Primary entry at day-0 close (`close_day0`), forward bars starting strictly at rx_idx + 1.
      2. Zero-lookahead robustness entry at day+1 open (`open_day1`), proving no close-bar peeking.
    """
    rx_idx = int(feat["rx_idx"])
    spy_rx_idx = int(feat["spy_rx_idx"])
    if rx_idx + TRADE_HORIZON_DAYS >= len(bars["dates"]):
        return None

    # Ensure trading continuity over the 15-day forward window (skip long halts)
    if _date_diff_days(bars["dates"][rx_idx], bars["dates"][rx_idx + TRADE_HORIZON_DAYS]) > 35:
        return None

    c0 = float(feat["entry_price_close0"])
    atr = float(feat["atr14_pre"])
    spy_c0 = float(spy["close"][spy_rx_idx])

    out: Dict[str, Any] = {}
    for h in (5, 10, 15):
        dt_h = bars["dates"][rx_idx + h]
        spy_idx_h = spy["date_to_idx"].get(dt_h)
        if spy_idx_h is None:
            return None
        ret_h = (float(bars["close"][rx_idx + h]) / c0 - 1.0) * 100.0
        spy_h = (float(spy["close"][spy_idx_h]) / spy_c0 - 1.0) * 100.0
        out[f"ret_{h}d"] = float(ret_h)
        out[f"spy_{h}d"] = float(spy_h)
        out[f"alpha_{h}d"] = float(ret_h - spy_h)

    # Open day+1 robustness check (strictly next morning open after day-0 close features)
    dt_1 = bars["dates"][rx_idx + 1]
    spy_idx_1 = spy["date_to_idx"].get(dt_1)
    if spy_idx_1 is None:
        return None
    open1 = float(bars["open"][rx_idx + 1])
    spy_open1 = float(spy["open"][spy_idx_1])
    out["entry_price_open1"] = open1
    out["overnight_gap_day1_pct"] = float((open1 / c0 - 1.0) * 100.0)

    for h in (5, 10, 15):
        dt_h = bars["dates"][rx_idx + h]
        spy_idx_h = spy["date_to_idx"][dt_h]
        ret_h_o1 = (float(bars["close"][rx_idx + h]) / open1 - 1.0) * 100.0
        spy_h_o1 = (float(spy["close"][spy_idx_h]) / spy_open1 - 1.0) * 100.0
        out[f"ret_{h}d_open1"] = float(ret_h_o1)
        out[f"alpha_{h}d_open1"] = float(ret_h_o1 - spy_h_o1)

    # Pessimistic stop/target simulation (close_day0 entry, 15 trading day horizon)
    stop_c0 = c0 - STOP_ATR_MULT * atr
    target_c0 = c0 + TARGET_ATR_MULT * atr
    if stop_c0 <= 0:
        return None
    sim_c0 = _simulate_pessimistic_trade(
        entry_price=c0,
        stop=stop_c0,
        target=target_c0,
        bars=bars,
        spy=spy,
        start_bar_idx=rx_idx + 1,
        end_bar_idx=rx_idx + TRADE_HORIZON_DAYS,
        spy_entry_price=spy_c0,
    )
    if sim_c0 is None:
        return None

    out["stop_close0"] = float(stop_c0)
    out["target_close0"] = float(target_c0)
    out["trade_outcome"] = sim_c0["outcome"]
    out["trade_exit_date"] = sim_c0["exit_date"]
    out["trade_hold_days"] = sim_c0["hold_days"]
    out["trade_exit_price"] = sim_c0["exit_price"]
    out["trade_ret_pct"] = sim_c0["ret_pct"]
    out["trade_ret_gap_pct"] = sim_c0["ret_gap_pct"]
    out["trade_spy_pct"] = sim_c0["spy_ret_pct"]
    out["trade_alpha_pct"] = sim_c0["alpha_pct"]
    out["trade_alpha_gap_pct"] = sim_c0["alpha_gap_pct"]
    out["trade_r_multiple"] = sim_c0["r_multiple"]
    out["trade_r_multiple_gap"] = sim_c0["r_multiple_gap"]

    # Pessimistic stop/target simulation from open_day1 (strict next-morning open)
    stop_o1 = open1 - STOP_ATR_MULT * atr
    target_o1 = open1 + TARGET_ATR_MULT * atr
    if stop_o1 <= 0:
        return None
    sim_o1 = _simulate_pessimistic_trade(
        entry_price=open1,
        stop=stop_o1,
        target=target_o1,
        bars=bars,
        spy=spy,
        start_bar_idx=rx_idx + 1,
        end_bar_idx=rx_idx + TRADE_HORIZON_DAYS,
        spy_entry_price=spy_open1,
    )
    if sim_o1 is None:
        return None
    out["trade_outcome_open1"] = sim_o1["outcome"]
    out["trade_ret_open1_pct"] = sim_o1["ret_pct"]
    out["trade_alpha_open1_pct"] = sim_o1["alpha_pct"]
    out["trade_r_multiple_open1"] = sim_o1["r_multiple"]

    return out
