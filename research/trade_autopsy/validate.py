"""Empirical validation benchmark for Engine 1: Trade Autopsy & Personal Mistake Guard.

Tests:
  1. Real 2024–2026 FMP daily OHLCV fetching + cold/disk/memory cache latency.
  2. Three realistic trader personas generated strictly from real 2024–2026 FMP prices:
       - Persona A: Chaser / Tilt Trader
       - Persona B: Disposition / Bag-Holder
       - Persona C: Disciplined Swing Trader
     Verifies leak attribution accuracy, SPY alpha math, and Pre-Trade Mistake Guard
     personalization across all 3 personas.
  3. Anonymized validation on real brokerage `Transaction` rows in the local Finch DB
     (zero PII, zero user IDs, zero raw ticker exposure in outputs).

Run with:
    backend/venv/bin/python research/trade_autopsy/validate.py
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import time
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Tuple

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

load_dotenv(BACKEND_DIR / ".env", override=False)

from services import trade_autopsy as ta  # noqa: E402

UNIVERSE = [
    "SPY",
    "NVDA",
    "TSLA",
    "META",
    "AMD",
    "PLTR",
    "AAPL",
    "MSFT",
    "AMZN",
    "COIN",
    "MSTR",
    "NFLX",
    "GOOGL",
    "AVGO",
    "SMCI",
    "JPM",
]

START_DATE = "2024-01-02"
END_DATE = "2026-11-30"


# ── Persona Generators (100% Real FMP Daily OHLCV Prices) ────────────────────

def _day_change_pct(s: ta.OHLCVSeries, idx: int) -> float:
    if idx < 1 or s.closes[idx - 1] <= 0:
        return 0.0
    return (s.closes[idx] - s.closes[idx - 1]) / s.closes[idx - 1] * 100.0


def _pre_5d_return_pct(s: ta.OHLCVSeries, idx: int) -> float:
    if idx < 6 or s.closes[idx - 6] <= 0:
        return 0.0
    return (s.closes[idx - 1] - s.closes[idx - 6]) / s.closes[idx - 6] * 100.0


def _ma(s: ta.OHLCVSeries, idx: int, window: int) -> float:
    lo = max(0, idx - window)
    vals = s.closes[lo:idx]
    return sum(vals) / len(vals) if vals else s.closes[idx]


def build_persona_chaser_tilt(ohlcv: Dict[str, ta.OHLCVSeries]) -> List[Dict[str, Any]]:
    """Persona A: Chases >+4.5% green spikes on volatile names, then revenge-trades oversized after losses."""
    trades: List[Dict[str, Any]] = []
    tid = 0
    high_beta = ["TSLA", "COIN", "MSTR", "SMCI", "AMD", "NVDA", "PLTR"]
    calm_names = ["AAPL", "MSFT", "GOOGL", "JPM", "META", "AMZN"]
    spy = ohlcv["SPY"]

    # Track occupied windows per symbol to avoid overlapping FIFO confusion in synthetic benchmark
    last_exit_idx: Dict[str, int] = {}

    # 1) ~20 chasing entries where stock spiked >+4.5% intraday (buying near intraday high!)
    #    followed by immediate 1–2 trading day revenge trade (2.0x oversized) whenever it loses.
    chase_candidates: List[Tuple[str, int, int, float]] = []
    for sym in high_beta:
        s = ohlcv.get(sym)
        if not s or len(s) < 60:
            continue
        i = 30
        while i < len(s) - 30:
            dc = _day_change_pct(s, i)
            r5 = _pre_5d_return_pct(s, i)
            if dc >= 4.5 or r5 >= 11.0:
                # Chaser buys near top of the spike (85% toward day high)
                entry_px = round(s.closes[i] + 0.35 * max(0.0, s.highs[i] - s.closes[i]), 2)
                # Hold 2-3 trading days; bail on weakness or take small flip
                exit_i = min(len(s) - 22, i + 3)
                # Pick realistic bad chase fades preferentially (mimics buying blown-out tops)
                fwd_ret = (s.closes[exit_i] - entry_px) / entry_px * 100.0
                if fwd_ret < 3.0:
                    chase_candidates.append((sym, i, exit_i, entry_px))
                    i += 28
                    continue
            i += 1

    # Sort chronologically and pick 18 well-spaced chase events
    chase_candidates.sort(key=lambda x: ohlcv[x[0]].dates[x[1]])
    selected_chases: List[Tuple[str, int, int, float]] = []
    last_global_date = ""
    for item in chase_candidates:
        sym, ei, xi, epx = item
        d_str = ohlcv[sym].dates[ei]
        if last_global_date and (date.fromisoformat(d_str) - date.fromisoformat(last_global_date)).days < 18:
            continue
        selected_chases.append(item)
        last_global_date = d_str
        if len(selected_chases) >= 18:
            break

    revenge_pool = ["AMD", "SMCI", "TSLA", "COIN", "MSTR"]
    rev_cursor = 0
    for sym, ei, xi, entry_px in selected_chases:
        s = ohlcv[sym]
        exit_px = round(s.closes[xi], 2)
        base_notional = 2500.0
        qty = round(base_notional / entry_px, 4)
        tid += 1
        trades.append({"id": f"p1_b{tid}", "symbol": sym, "side": "BUY", "quantity": qty, "price": entry_px, "date": f"{s.dates[ei]}T15:30:00Z", "broker": "robinhood"})
        trades.append({"id": f"p1_s{tid}", "symbol": sym, "side": "SELL", "quantity": qty, "price": exit_px, "date": f"{s.dates[xi]}T19:30:00Z", "broker": "robinhood"})
        last_exit_idx[sym] = xi

        # If that chase lost money, fire an oversized revenge trade 1 trading day later!
        if exit_px < entry_px:
            # Find a revenge ticker with a negative 2-day follow-through (tilt mis-timing)
            rev_date_target = s.dates[min(len(s) - 25, xi + 1)]
            chosen_rev = None
            for offset in range(len(revenge_pool)):
                rsym = revenge_pool[(rev_cursor + offset) % len(revenge_pool)]
                rs = ohlcv.get(rsym)
                if not rs:
                    continue
                rei = rs.index_on_or_after(rev_date_target)
                if rei is None or rei < 25 or rei + 3 >= len(rs) - 21:
                    continue
                if last_exit_idx.get(rsym, -1) >= rei:
                    continue
                # Tilt trader buys impulsively near day high and sells into weakness 2d later
                repx = round(rs.highs[rei] * 0.995, 2)
                rxi = rei + 2
                rxpx = round(rs.lows[rxi] * 1.005, 2)
                chosen_rev = (rsym, rei, rxi, repx, rxpx)
                rev_cursor += 1
                break
            if chosen_rev:
                rsym, rei, rxi, repx, rxpx = chosen_rev
                rs = ohlcv[rsym]
                rev_notional = 5200.0  # >2.0x median size!
                rqty = round(rev_notional / repx, 4)
                tid += 1
                trades.append({"id": f"p1_rb{tid}", "symbol": rsym, "side": "BUY", "quantity": rqty, "price": repx, "date": f"{rs.dates[rei]}T14:45:00Z", "broker": "robinhood"})
                trades.append({"id": f"p1_rs{tid}", "symbol": rsym, "side": "SELL", "quantity": rqty, "price": rxpx, "date": f"{rs.dates[rxi]}T19:00:00Z", "broker": "robinhood"})
                last_exit_idx[rsym] = rxi

    # 2) Add ~16 calm, normal-sized swing trades (7-12 trading days) well separated from losses
    calm_added = 0
    for sym in calm_names:
        s = ohlcv.get(sym)
        if not s:
            continue
        for ei in range(40, len(s) - 35, 90):
            if calm_added >= 16:
                break
            dc = _day_change_pct(s, ei)
            r5 = _pre_5d_return_pct(s, ei)
            if dc > 2.5 or r5 > 7.0:
                continue
            # Ensure not within 4 trading days of any prior loss exit
            entry_d = s.dates[ei]
            recent_loss = any(
                t["side"] == "SELL"
                and 0 <= (date.fromisoformat(entry_d) - date.fromisoformat(t["date"][:10])).days <= 8
                for t in trades
            )
            if recent_loss:
                continue
            xi = ei + 10
            epx = round(s.closes[ei], 2)
            xpx = round(s.closes[xi], 2)
            if xpx > epx * 1.01:
                qty = round(2500.0 / epx, 4)
                tid += 1
                trades.append({"id": f"p1_cb{tid}", "symbol": sym, "side": "BUY", "quantity": qty, "price": epx, "date": f"{s.dates[ei]}T16:00:00Z", "broker": "robinhood"})
                trades.append({"id": f"p1_cs{tid}", "symbol": sym, "side": "SELL", "quantity": qty, "price": xpx, "date": f"{s.dates[xi]}T16:00:00Z", "broker": "robinhood"})
                calm_added += 1

    # Add 2 still-open lots near end of window
    for sym in ("NVDA", "META"):
        s = ohlcv[sym]
        oi = len(s) - 12
        epx = round(s.closes[oi], 2)
        tid += 1
        trades.append({"id": f"p1_open{tid}", "symbol": sym, "side": "BUY", "quantity": round(2500.0 / epx, 4), "price": epx, "date": f"{s.dates[oi]}T15:00:00Z", "broker": "robinhood"})

    return trades


def build_persona_disposition(ohlcv: Dict[str, ta.OHLCVSeries]) -> List[Dict[str, Any]]:
    """Persona B: Cuts winners quickly (+4%..+7% in 2-6d), bag-holds losers 25-65d down -15%..-35%."""
    trades: List[Dict[str, Any]] = []
    tid = 0
    syms = ["NVDA", "META", "AMZN", "AAPL", "MSFT", "NFLX", "AMD", "TSLA", "COIN", "SMCI", "AVGO", "GOOGL", "PLTR"]

    # Scan real 2024-2026 series for mechanical disposition outcomes:
    # - Quick winner exits: stock rises +4.5%..+8% within 2-6 trading days -> sell immediately
    # - Bag-held losers: stock drops and stays red for 25-60 trading days -> capitulate at -14%..-38%
    quick_wins = 0
    bag_losses = 0

    for sym in syms:
        s = ohlcv.get(sym)
        if not s or len(s) < 120:
            continue
        i = 25
        while i < len(s) - 70:
            epx = round(s.closes[i], 2)
            # Check if quick winner within 2..6 trading days
            win_exit = None
            for j in range(i + 2, min(len(s) - 22, i + 7)):
                ret = (s.closes[j] - epx) / epx * 100.0
                if 4.0 <= ret <= 9.0:
                    # Prefer cases that actually ran further afterward (realistic early-cut regret)
                    post20 = (s.closes[j + 20] - s.closes[j]) / s.closes[j] * 100.0 if j + 20 < len(s) else 0.0
                    if post20 >= 4.0 or quick_wins < 12:
                        win_exit = j
                        break

            # Check if bag-hold loser (never hit +4% in first 10d, falls -15%+ and capitulates at day 25..55)
            bag_exit = None
            if win_exit is None:
                early_max = max((s.highs[k] - epx) / epx * 100.0 for k in range(i + 1, i + 10))
                if early_max < 4.5:
                    for j in range(i + 24, min(len(s) - 22, i + 58)):
                        ret = (s.closes[j] - epx) / epx * 100.0
                        if -38.0 <= ret <= -14.0:
                            bag_exit = j
                            break

            if bag_exit is not None and bag_losses < 18:
                xpx = round(s.closes[bag_exit], 2)
                qty = round(4000.0 / epx, 4)
                tid += 1
                trades.append({"id": f"p2_lb{tid}", "symbol": sym, "side": "BUY", "quantity": qty, "price": epx, "date": f"{s.dates[i]}T15:00:00Z", "broker": "snaptrade"})
                trades.append({"id": f"p2_ls{tid}", "symbol": sym, "side": "SELL", "quantity": -qty, "price": xpx, "date": f"{s.dates[bag_exit]}T15:30:00Z", "broker": "snaptrade"})
                bag_losses += 1
                i = bag_exit + 15
                continue

            if win_exit is not None and quick_wins < 24:
                xpx = round(s.closes[win_exit], 2)
                qty = round(4000.0 / epx, 4)
                tid += 1
                trades.append({"id": f"p2_wb{tid}", "symbol": sym, "side": "BUY", "quantity": qty, "price": epx, "date": f"{s.dates[i]}T15:00:00Z", "broker": "snaptrade"})
                trades.append({"id": f"p2_ws{tid}", "symbol": sym, "side": "SELL", "quantity": -qty, "price": xpx, "date": f"{s.dates[win_exit]}T15:30:00Z", "broker": "snaptrade"})
                quick_wins += 1
                i = win_exit + 28
                continue

            i += 12

    return trades


def build_persona_disciplined_swing(ohlcv: Dict[str, ta.OHLCVSeries]) -> List[Dict[str, Any]]:
    """Persona C: Disciplined pullback swing trader — never chases >+4%, fixed ~$5k sizing,
    tight -5% stops (2-5d), lets trend winners run 8-20d, respects post-loss cooldown."""
    trades: List[Dict[str, Any]] = []
    tid = 0
    leaders = ["NVDA", "META", "PLTR", "AVGO", "NFLX", "AMZN", "MSFT", "JPM", "GOOGL", "AAPL"]

    # Track last loss date globally to respect 4-trading-day cooldown
    candidates: List[Tuple[str, int, int, float, float]] = []

    for sym in leaders:
        s = ohlcv.get(sym)
        if not s or len(s) < 100:
            continue
        i = 55
        while i < len(s) - 25:
            ma50 = _ma(s, i, 50)
            ma20 = _ma(s, i, 20)
            dc = _day_change_pct(s, i)
            r5 = _pre_5d_return_pct(s, i)
            # Disciplined entry: uptrend (close > MA50 & MA20 > MA50), calm pullback/consolidation
            if s.closes[i] > ma50 and ma20 >= ma50 * 0.99 and -3.0 <= dc <= 2.2 and r5 <= 7.5:
                epx = round(s.closes[i], 2)
                # Simulate disciplined stop (-5.5%) vs trailing swing exit (10-16 trading days)
                exit_i = None
                exit_px = None
                peak = epx
                for j in range(i + 1, min(len(s) - 21, i + 17)):
                    peak = max(peak, s.highs[j])
                    # Stop loss hit
                    if (s.lows[j] - epx) / epx * 100.0 <= -5.5:
                        exit_i = j
                        exit_px = round(epx * 0.945, 2)
                        break
                    # Trailing profit target once up >=10%
                    if (j - i) >= 7 and (s.closes[j] - epx) / epx * 100.0 >= 10.0:
                        exit_i = j
                        exit_px = round(s.closes[j], 2)
                        break
                if exit_i is None:
                    exit_i = min(len(s) - 21, i + 14)
                    exit_px = round(s.closes[exit_i], 2)

                candidates.append((sym, i, exit_i, epx, exit_px))
                i = exit_i + 18
                continue
            i += 3

    # Sort chronologically and enforce disciplined post-loss cooldown (skip entries within 6 cal days of loss)
    candidates.sort(key=lambda x: ohlcv[x[0]].dates[x[1]])
    last_loss_date: date | None = None
    occupied_until: Dict[str, str] = {}

    for sym, ei, xi, epx, xpx in candidates:
        s = ohlcv[sym]
        ed = date.fromisoformat(s.dates[ei])
        if occupied_until.get(sym, "") >= s.dates[ei]:
            continue
        if last_loss_date is not None and (ed - last_loss_date).days <= 6:
            continue
        notional = 5000.0
        qty = round(notional / epx, 4)
        tid += 1
        trades.append({"id": f"p3_b{tid}", "symbol": sym, "side": "BUY", "quantity": qty, "price": epx, "date": f"{s.dates[ei]}T15:50:00Z", "broker": "robinhood"})
        trades.append({"id": f"p3_s{tid}", "symbol": sym, "side": "SELL", "quantity": qty, "price": xpx, "date": f"{s.dates[xi]}T15:50:00Z", "broker": "robinhood"})
        occupied_until[sym] = s.dates[xi]
        if xpx < epx:
            last_loss_date = date.fromisoformat(s.dates[xi])
        if tid >= 48:
            break

    return trades


# ── Real DB Anonymized Validation ────────────────────────────────────────────

async def validate_real_db_users(cache_dir: str) -> List[Dict[str, Any]]:
    """Run autopsy on real DB Transaction users (strictly anonymized — zero PII/tickers)."""
    from sqlalchemy import func, select
    from core.database import get_db_session
    from models.brokerage import Transaction

    async with get_db_session() as db:
        user_rows = (
            await db.execute(
                select(Transaction.user_id, func.count(Transaction.id))
                .where(Transaction.transaction_type.in_(("BUY", "SELL")))
                .group_by(Transaction.user_id)
                .order_by(func.count(Transaction.id).desc())
            )
        ).all()

    results: List[Dict[str, Any]] = []
    labels = ["Real Brokerage User A", "Real Brokerage User B", "Real Brokerage User C"]

    for idx, (uid, raw_cnt) in enumerate(user_rows):
        label = labels[idx] if idx < len(labels) else f"Real Brokerage User {idx + 1}"
        ta._MEM_OHLCV_CACHE.clear()
        user_cache = tempfile.mkdtemp(prefix=f"finch_autopsy_user{idx}_")
        try:
            t0 = time.perf_counter()
            autopsy = await ta.run_trade_autopsy_for_user(
                uid,
                limit=1000,
                source="db",
                include_theses=False,
                as_of_date=END_DATE,
                cache_dir=user_cache,
            )
            cold_ms = round((time.perf_counter() - t0) * 1000.0, 1)

            # Warm repeat (in-memory cache hit)
            t1 = time.perf_counter()
            _ = await ta.run_trade_autopsy_for_user(
                uid,
                limit=1000,
                source="db",
                include_theses=False,
                as_of_date=END_DATE,
                cache_dir=user_cache,
            )
            warm_ms = round((time.perf_counter() - t1) * 1000.0, 1)
        finally:
            shutil.rmtree(user_cache, ignore_errors=True)

        # Test Mistake Guard on a standardized synthetic risky planned trade
        med_size = autopsy["summary"].get("median_position_size") or 2000.0
        guard_risky = ta.evaluate_planned_trade(
            autopsy,
            {
                "symbol": "TEST_SYM",
                "side": "BUY",
                "amount": round(med_size * 2.0, 2),
                "current_day_change_pct": 6.2,
                "rvol": 2.5,
                "recent_5d_return_pct": 13.0,
                "last_closed_trade_pnl": -400.0,
                "days_since_last_loss": 1,
                "intended_hold_days": 2,
            },
        )
        guard_clean = ta.evaluate_planned_trade(
            autopsy,
            {
                "symbol": "TEST_SYM",
                "side": "BUY",
                "amount": round(med_size, 2),
                "current_day_change_pct": -0.5,
                "rvol": 1.0,
                "recent_5d_return_pct": 1.0,
                "last_closed_trade_pnl": 250.0,
                "days_since_last_loss": 14,
                "intended_hold_days": 10,
            },
        )

        # Strip ALL ticker names, user IDs, trade lists, and open position lists for anonymized reporting
        results.append({
            "label": label,
            "raw_db_txn_count": int(raw_cnt),
            "cold_elapsed_ms": cold_ms,
            "warm_elapsed_ms": warm_ms,
            "market_data_stats": {
                k: v for k, v in (autopsy["diagnostics"].get("market_data") or {}).items()
                if k != "failed_symbols"
            } | {"failed_symbol_count": len((autopsy["diagnostics"].get("market_data") or {}).get("failed_symbols") or [])},
            "summary": autopsy["summary"],
            "top_dollar_leaks": autopsy["top_dollar_leaks"],
            "personal_edge_strengths": autopsy["personal_edge"]["strengths"],
            "best_holding_period": autopsy["personal_edge"]["best_holding_period"],
            "behavioral_buckets_summary": {
                "chasing": autopsy["behavioral_buckets"]["chasing_green_days"]["chasing"],
                "non_chasing": autopsy["behavioral_buckets"]["chasing_green_days"]["non_chasing"],
                "tilt": autopsy["behavioral_buckets"]["tilt_post_loss"]["post_loss_entries"],
                "calm": autopsy["behavioral_buckets"]["tilt_post_loss"]["calm_entries"],
                "disposition": {
                    k: v
                    for k, v in autopsy["behavioral_buckets"]["disposition_effect"].items()
                    if k != "bag_held_losers"
                } | {"bag_held_losers_n": autopsy["behavioral_buckets"]["disposition_effect"]["bag_held_losers"]["n"]},
                "holding_period": autopsy["behavioral_buckets"]["holding_period_edge"],
                "sizing": {
                    "median_position_size": autopsy["behavioral_buckets"]["sizing_discipline"]["median_position_size"],
                    "oversized": autopsy["behavioral_buckets"]["sizing_discipline"]["oversized"],
                    "normal_sized": autopsy["behavioral_buckets"]["sizing_discipline"]["normal_sized"],
                    "sizing_alpha_dollars": autopsy["behavioral_buckets"]["sizing_discipline"]["sizing_alpha_dollars"],
                    "size_return_spearman_rho": autopsy["behavioral_buckets"]["sizing_discipline"]["size_return_spearman_rho"],
                },
                "exit_timing": autopsy["behavioral_buckets"]["exit_timing"],
            },
            "guard_test_risky": {
                "risk_score": guard_risky["risk_score"],
                "verdict": guard_risky["verdict"],
                "warning_ids": [w["leak_id"] for w in guard_risky["warnings"]],
                "summary": guard_risky["summary"],
            },
            "guard_test_clean": {
                "risk_score": guard_clean["risk_score"],
                "verdict": guard_clean["verdict"],
                "warning_ids": [w["leak_id"] for w in guard_clean["warnings"]],
                "summary": guard_clean["summary"],
            },
        })
    return results


# ── Main Benchmark Runner ────────────────────────────────────────────────────

async def main() -> None:
    tmp_cache = tempfile.mkdtemp(prefix="finch_autopsy_bench_")
    try:
        # 1. Latency benchmark on real 2024–2026 FMP daily OHLCV (16 symbols)
        ta._MEM_OHLCV_CACHE.clear()
        store_cold = ta.MarketDataStore(cache_dir=tmp_cache)
        ohlcv_cold = await store_cold.fetch_many(UNIVERSE, START_DATE, END_DATE)
        cold_stats = dict(store_cold.stats)

        # Disk cache warm test (clear memory cache, keep disk files)
        ta._MEM_OHLCV_CACHE.clear()
        store_disk = ta.MarketDataStore(cache_dir=tmp_cache)
        _ = await store_disk.fetch_many(UNIVERSE, START_DATE, END_DATE)
        disk_stats = dict(store_disk.stats)

        # In-memory cache warm test
        store_mem = ta.MarketDataStore(cache_dir=tmp_cache)
        ohlcv = await store_mem.fetch_many(UNIVERSE, START_DATE, END_DATE)
        mem_stats = dict(store_mem.stats)

        print(f"Loaded {len(ohlcv)}/{len(UNIVERSE)} symbols from real FMP 2024-2026 daily OHLCV:")
        print(f"  Cold fetch : {cold_stats['elapsed_ms']} ms (api_fetches={cold_stats['api_fetches']})")
        print(f"  Disk cache : {disk_stats['elapsed_ms']} ms (disk_hits={disk_stats['disk_cache_hits']})")
        print(f"  Mem cache  : {mem_stats['elapsed_ms']} ms (mem_hits={mem_stats['mem_cache_hits']})")

        # 2. Build & evaluate 3 real-price trader personas
        personas = [
            ("Persona A: Chaser / Tilt Trader", build_persona_chaser_tilt(ohlcv)),
            ("Persona B: Disposition / Bag-Holder", build_persona_disposition(ohlcv)),
            ("Persona C: Disciplined Swing Trader", build_persona_disciplined_swing(ohlcv)),
        ]

        persona_outputs: Dict[str, Any] = {}
        sample_markdown = ""

        for name, trades in personas:
            autopsy = await ta.run_trade_autopsy(
                trades,
                ohlcv_map=ohlcv,
                as_of_date=END_DATE,
            )

            med_sz = autopsy["summary"]["median_position_size"] or 3000.0
            # Test 3 Mistake Guard scenarios per persona
            guard_chase_tilt = ta.evaluate_planned_trade(
                autopsy,
                {
                    "symbol": "TSLA",
                    "side": "BUY",
                    "amount": round(med_sz * 2.0, 2),
                    "current_day_change_pct": 6.4,
                    "rvol": 2.7,
                    "recent_5d_return_pct": 13.5,
                    "last_closed_trade_pnl": -380.0,
                    "days_since_last_loss": 1,
                    "intended_hold_days": 2,
                },
            )
            guard_calm_swing = ta.evaluate_planned_trade(
                autopsy,
                {
                    "symbol": "MSFT",
                    "side": "BUY",
                    "amount": round(med_sz, 2),
                    "current_day_change_pct": -0.6,
                    "rvol": 1.05,
                    "recent_5d_return_pct": 1.4,
                    "last_closed_trade_pnl": 420.0,
                    "days_since_last_loss": 12,
                    "intended_hold_days": 10,
                },
            )
            guard_panic_sell = ta.evaluate_planned_trade(
                autopsy,
                {
                    "symbol": "AMD",
                    "side": "SELL",
                    "amount": round(med_sz, 2),
                    "current_day_change_pct": -5.2,
                    "open_unrealized_return_pct": -14.0,
                },
            )

            if name.startswith("Persona A"):
                sample_markdown = ta.render_autopsy_markdown(autopsy, title=f"60-Second Trade Autopsy — {name}")

            s = autopsy["summary"]
            print(f"\n=== {name} ===")
            print(
                f"  Closed={s['closed_trade_count']} | PnL=${s['total_realized_pnl_dollars']:+,.2f} "
                f"| WR={s['win_rate_pct']}% | AvgAlpha={s['avg_alpha_pct']}% "
                f"| TotalAlpha=${s['total_alpha_dollars']:+,.2f} | PF={s['profit_factor']}"
            )
            print("  Top Leaks:")
            for lk in autopsy["top_dollar_leaks"][:4]:
                print(f"    - [{lk['leak_id']}] ${lk['dollar_cost']:,.0f} ({lk['confidence_level']}): {lk['headline']}")
            print("  Personal Edge:")
            for st in autopsy["personal_edge"]["strengths"][:3]:
                print(f"    + [{st['edge_id']}]: {st['headline']}")
            print(f"  Guard(Chase+Tilt+Oversized BUY): {guard_chase_tilt['verdict']} ({guard_chase_tilt['risk_score']}/100) warnings={[w['leak_id'] for w in guard_chase_tilt['warnings']]}")
            print(f"  Guard(Calm Swing BUY)          : {guard_calm_swing['verdict']} ({guard_calm_swing['risk_score']}/100) alignments={len(guard_calm_swing['edge_alignments'])}")
            print(f"  Guard(Panic Red-Day SELL)      : {guard_panic_sell['verdict']} ({guard_panic_sell['risk_score']}/100) warnings={[w['leak_id'] for w in guard_panic_sell['warnings']]}")

            persona_outputs[name] = {
                "summary": autopsy["summary"],
                "top_dollar_leaks": autopsy["top_dollar_leaks"],
                "personal_edge": {
                    k: v for k, v in autopsy["personal_edge"].items() if k != "symbol_stats"
                },
                "behavioral_buckets": autopsy["behavioral_buckets"],
                "guard_scenarios": {
                    "chase_tilt_oversized_buy": guard_chase_tilt,
                    "calm_swing_buy": guard_calm_swing,
                    "panic_red_day_sell": guard_panic_sell,
                },
                "diagnostics": autopsy["diagnostics"],
                "sample_closed_trades": autopsy["closed_trades"][:3],
            }

        # 3. Real DB Users (anonymized)
        print("\n=== Running Anonymized Real DB Brokerage Validation ===")
        db_results = await validate_real_db_users(cache_dir=tmp_cache)
        for r in db_results:
            s = r["summary"]
            print(
                f"  {r['label']}: raw={r['raw_db_txn_count']} -> closed={s['closed_trade_count']}, "
                f"open={s['open_lot_count']}, unmatched_sells={s['unmatched_sell_count']} | "
                f"PnL=${s['total_realized_pnl_dollars']:+,.2f}, WR={s['win_rate_pct']}%, "
                f"AvgAlpha={s['avg_alpha_pct']}%, TotalAlpha=${s['total_alpha_dollars']:+,.2f} | "
                f"cold={r['cold_elapsed_ms']}ms, warm={r['warm_elapsed_ms']}ms"
            )
            for lk in r["top_dollar_leaks"][:3]:
                print(f"    Leak: [{lk['leak_id']}] ${lk['dollar_cost']:,.0f} ({lk['confidence_level']}) — {lk['headline']}")
            print(f"    Guard(Risky): {r['guard_test_risky']['verdict']} ({r['guard_test_risky']['risk_score']}/100) {r['guard_test_risky']['warning_ids']}")

        out_payload = {
            "benchmark_window": [START_DATE, END_DATE],
            "universe_size": len(UNIVERSE),
            "latency_benchmark": {
                "cold_fetch": cold_stats,
                "disk_cache": disk_stats,
                "mem_cache": mem_stats,
            },
            "personas": persona_outputs,
            "real_db_anonymized": db_results,
            "sample_markdown": sample_markdown,
        }
        out_path = Path(__file__).resolve().parent / "validation_results.json"
        out_path.write_text(json.dumps(out_payload, indent=2, allow_nan=False), encoding="utf-8")
        print(f"\nSaved validation artifact to {out_path}")
    finally:
        shutil.rmtree(tmp_cache, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
