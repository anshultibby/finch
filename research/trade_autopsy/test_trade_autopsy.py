"""Unit tests for Engine 1: Trade Autopsy & Personal Mistake Guard.

Run with:
    backend/venv/bin/python -m pytest research/trade_autopsy/test_trade_autopsy.py -v
"""
from __future__ import annotations

import importlib.util
import json
import math
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

# Load backend/services/trade_autopsy.py directly so unit tests run cleanly
# even without ENCRYPTION_KEY / full FastAPI env loaded (backend/services/__init__.py
# eagerly instantiates EncryptionService).
BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

_MOD_PATH = BACKEND_DIR / "services" / "trade_autopsy.py"
_SPEC = importlib.util.spec_from_file_location("trade_autopsy", _MOD_PATH)
assert _SPEC and _SPEC.loader
_TA = importlib.util.module_from_spec(_SPEC)
sys.modules["trade_autopsy"] = _TA
_SPEC.loader.exec_module(_TA)

OHLCVSeries = _TA.OHLCVSeries
evaluate_planned_trade = _TA.evaluate_planned_trade
normalize_trades = _TA.normalize_trades
reconstruct_fifo_trades = _TA.reconstruct_fifo_trades
render_autopsy_markdown = _TA.render_autopsy_markdown
run_trade_autopsy_sync = _TA.run_trade_autopsy_sync


def _make_business_dates(start: date, count: int) -> list[str]:
    out = []
    d = start
    while len(out) < count:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def _flat_bars(
    dates: list[str],
    base_price: float = 100.0,
    daily_return: float = 0.0,
    volume: float = 1_000_000.0,
    overrides: dict[int, dict] | None = None,
) -> list[dict]:
    """Deterministic OHLCV series generator for exact hand-checkable math."""
    bars = []
    px = base_price
    overrides = overrides or {}
    for i, d in enumerate(dates):
        if i > 0:
            px = px * (1.0 + daily_return)
        bar = {
            "date": d,
            "open": round(px, 4),
            "high": round(px * 1.01, 4),
            "low": round(px * 0.99, 4),
            "close": round(px, 4),
            "volume": volume,
        }
        if i in overrides:
            bar.update(overrides[i])
            px = bar["close"]
        bars.append(bar)
    return bars


def test_fifo_lot_matching_negative_sell_and_unmatched():
    """Verify strict FIFO ordering, negative SnapTrade SELL qty, fee proration, and open/unmatched lots."""
    raw = [
        # Pre-window sell on MSFT (no prior BUY -> unmatched)
        {"id": "u1", "symbol": "MSFT", "side": "SELL", "quantity": -10, "price": 400.0, "amount": -4000.0, "date": "2025-01-06T15:00:00Z", "broker": "snaptrade"},
        # AAPL Lot 1: buy 100 @ 100
        {"id": "b1", "symbol": "AAPL", "side": "BUY", "quantity": 100, "price": 100.0, "amount": 10000.0, "date": "2025-01-06T14:30:00Z", "broker": "snaptrade", "fee": 2.0},
        # AAPL Lot 2: buy 100 @ 110
        {"id": "b2", "symbol": "AAPL", "side": "BUY", "quantity": 100, "price": 110.0, "amount": 11000.0, "date": "2025-01-10T14:30:00Z", "broker": "snaptrade", "fee": 2.0},
        # Sell 150 @ 120 (negative qty like SnapTrade) -> closes all 100 of Lot 1 (+2000) + 50 of Lot 2 (+500)
        {"id": "s1", "symbol": "AAPL", "side": "SELL", "quantity": -150, "price": 120.0, "amount": -18000.0, "date": "2025-01-16T15:00:00Z", "broker": "snaptrade", "fee": 3.0},
        # Invalid zero-price row should be skipped safely
        {"id": "bad", "symbol": "AAPL", "side": "BUY", "quantity": 10, "price": 0.0, "amount": 0.0, "date": "2025-01-16T15:00:00Z", "broker": "snaptrade"},
    ]

    norm, skipped = normalize_trades(raw)
    assert skipped == 1
    assert len(norm) == 4

    closed, open_lots, unmatched = reconstruct_fifo_trades(norm)
    assert len(unmatched) == 1
    assert unmatched[0]["symbol"] == "MSFT"
    assert unmatched[0]["unmatched_quantity"] == 10.0

    assert len(closed) == 2
    # First closed lot: 100 shares @ 100 -> 120, fees = 2.0 (buy) + 2.0 (2/3 of 3.0 sell) = 4.0
    c1 = closed[0]
    assert c1.quantity == 100.0
    assert c1.entry_price == 100.0
    assert c1.exit_price == 120.0
    assert math.isclose(c1.fees, 4.0, abs_tol=1e-6)
    assert math.isclose(c1.pnl_dollars, 1996.0, abs_tol=1e-6)
    assert c1.holding_days == 10

    # Second closed lot: 50 shares @ 110 -> 120, fees = 1.0 (half of buy) + 1.0 (1/3 of sell) = 2.0
    c2 = closed[1]
    assert c2.quantity == 50.0
    assert c2.entry_price == 110.0
    assert math.isclose(c2.fees, 2.0, abs_tol=1e-6)
    assert math.isclose(c2.pnl_dollars, 498.0, abs_tol=1e-6)
    assert c2.holding_days == 6

    # Remaining open lot: 50 shares of Lot 2 @ 110
    assert len(open_lots) == 1
    assert open_lots[0].symbol == "AAPL"
    assert math.isclose(open_lots[0].quantity_remaining, 50.0, abs_tol=1e-6)
    assert open_lots[0].entry_price == 110.0


def test_spy_alpha_mfe_mae_rvol_and_post_exit_math():
    """Verify exact OHLCV enrichment: gap%, intraday%, RVOL, 5d run-up, MFE/MAE, SPY alpha, +5d/+20d drift."""
    dates = _make_business_dates(date(2025, 1, 2), 65)
    # Entry on idx=25, exit on idx=30
    # Build SPY: flat 500 until idx=25, then +2% at idx=30 (510)
    spy_overrides = {
        25: {"open": 500.0, "high": 502.0, "low": 499.0, "close": 500.0},
        30: {"open": 509.0, "high": 511.0, "low": 508.0, "close": 510.0},
    }
    spy_bars = _flat_bars(dates, base_price=500.0, overrides=spy_overrides)

    # Build NVDA:
    # idx 19..24: rises from 100 to 112 (+12% 5-day run-up strictly before entry day idx=25)
    # idx 25 (entry): prev_close=112, open=116.48 (+4% gap), close=118.81 (+6.08% day chg), vol=3M (3x RVOL vs 1M avg)
    # idx 27 (during hold): high=130.0 (MFE), low=105.0 (MAE)
    # idx 30 (exit): close=125.0 -> buy @ 118.0, sell @ 125.0 (+5.9322% return)
    # idx 35 (+5d post-exit): close=137.5 (+10% post-exit 5d)
    # idx 50 (+20d post-exit): close=150.0 (+20% post-exit 20d)
    nvda_overrides = {
        19: {"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 1_000_000},
        24: {"open": 111.0, "high": 113.0, "low": 110.0, "close": 112.0, "volume": 1_000_000},
        25: {"open": 116.48, "high": 119.5, "low": 115.0, "close": 118.8096, "volume": 3_000_000},
        27: {"open": 118.0, "high": 130.0, "low": 105.0, "close": 120.0, "volume": 1_000_000},
        30: {"open": 124.0, "high": 126.0, "low": 123.0, "close": 125.0, "volume": 1_000_000},
        35: {"open": 136.0, "high": 138.0, "low": 135.0, "close": 137.5, "volume": 1_000_000},
        50: {"open": 149.0, "high": 151.0, "low": 148.0, "close": 150.0, "volume": 1_000_000},
    }
    nvda_bars = _flat_bars(dates, base_price=100.0, volume=1_000_000.0, overrides=nvda_overrides)
    # Keep days 20..23 smooth between 100 and 112 so 19..24 stay clean
    for k in (20, 21, 22, 23):
        nvda_bars[k]["close"] = 100.0 + (k - 19) * 2.5

    ohlcv = {
        "SPY": OHLCVSeries.from_bars("SPY", spy_bars),
        "NVDA": OHLCVSeries.from_bars("NVDA", nvda_bars),
    }

    trades = [
        {"id": "t1", "symbol": "NVDA", "side": "BUY", "quantity": 100, "price": 118.0, "amount": 11800.0, "date": dates[25], "broker": "robinhood"},
        {"id": "t2", "symbol": "NVDA", "side": "SELL", "quantity": 100, "price": 125.0, "amount": 12500.0, "date": dates[30], "broker": "robinhood"},
    ]

    autopsy = run_trade_autopsy_sync(trades, ohlcv_map=ohlcv, as_of_date=dates[-1])
    ct = autopsy["closed_trades"][0]

    assert math.isclose(ct["entry_day_gap_pct"], 4.0, abs_tol=0.05)
    assert math.isclose(ct["entry_day_intraday_pct"], 2.0, abs_tol=0.05)
    assert math.isclose(ct["entry_rvol"], 3.0, abs_tol=0.05)
    assert math.isclose(ct["pre_entry_5d_return_pct"], 12.0, abs_tol=0.05)
    assert ct["is_chasing_green"] is True

    # Return = (125 - 118) / 118 = +5.9322%, SPY = +2.0% -> alpha = +3.93%
    expected_ret = (125.0 - 118.0) / 118.0 * 100.0
    assert math.isclose(ct["return_pct"], expected_ret, abs_tol=0.05)
    assert math.isclose(ct["spy_return_pct"], 2.0, abs_tol=0.02)
    assert math.isclose(ct["alpha_pct"], expected_ret - 2.0, abs_tol=0.05)
    # Alpha dollars = 700 - (11800 * 0.02) = 700 - 236 = 464.0
    assert math.isclose(ct["alpha_dollars"], 464.0, abs_tol=0.5)

    # MFE = (130 - 118)/118 = +10.17%, MAE = (105 - 118)/118 = -11.02%
    assert math.isclose(ct["mfe_pct"], (130.0 - 118.0) / 118.0 * 100.0, abs_tol=0.05)
    assert math.isclose(ct["mae_pct"], (105.0 - 118.0) / 118.0 * 100.0, abs_tol=0.05)

    # Post-exit +5d = (137.5 - 125)/125 = +10%, +20d = (150 - 125)/125 = +20%
    assert math.isclose(ct["post_exit_5d_return_pct"], 10.0, abs_tol=0.05)
    assert math.isclose(ct["post_exit_20d_return_pct"], 20.0, abs_tol=0.05)
    assert ct["is_early_winner_cut"] is True

    # Ensure full JSON serializability (no numpy types / NaNs)
    serialized = json.dumps(autopsy, allow_nan=False)
    assert len(serialized) > 500


def test_leak_attribution_and_pre_trade_guard_personalization():
    """Verify leak detection ranks real dollar leaks and Mistake Guard personalizes warnings."""
    dates = _make_business_dates(date(2025, 1, 2), 200)
    spy_bars = _flat_bars(dates, base_price=500.0, daily_return=0.0003)

    # Construct an equity where days 30, 45, 60, 75, 90, 105 are +6% green-day chases that fail,
    # and calm pullback entries on days 120, 130, 140, 150, 160, 170 win consistently.
    overrides = {}
    chase_days = [30, 45, 60, 75, 90, 105]
    for d_idx in chase_days:
        overrides[d_idx - 1] = {"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0}
        overrides[d_idx] = {"open": 105.0, "high": 107.0, "low": 104.0, "close": 106.0, "volume": 2_500_000}
        overrides[d_idx + 2] = {"open": 96.0, "high": 97.0, "low": 94.0, "close": 95.0}
        # Revenge trade right next day (d_idx + 3) also loses!
        overrides[d_idx + 3] = {"open": 95.0, "high": 96.0, "low": 93.0, "close": 95.0}
        overrides[d_idx + 5] = {"open": 89.0, "high": 90.0, "low": 87.0, "close": 88.0}

    # Reset flat price to 100 well before calm entries so 5d pre-entry runup is 0%
    overrides[115] = {"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0}
    calm_days = [125, 136, 147, 158, 169, 180]
    for d_idx in calm_days:
        overrides[d_idx - 1] = {"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0}
        overrides[d_idx] = {"open": 99.5, "high": 100.5, "low": 99.0, "close": 100.0}
        overrides[d_idx + 7] = {"open": 107.0, "high": 109.0, "low": 106.0, "close": 108.0}
        overrides[d_idx + 8] = {"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0}

    abc_bars = _flat_bars(dates, base_price=100.0, overrides=overrides)
    ohlcv = {
        "SPY": OHLCVSeries.from_bars("SPY", spy_bars),
        "ABC": OHLCVSeries.from_bars("ABC", abc_bars),
    }

    trades = []
    # 6 chasing losses ($2,000 size -> -$208 each) + 6 oversized tilt revenge losses ($4,500 size -> -$331 each)
    for idx, d_idx in enumerate(chase_days):
        trades.append({"id": f"cb{idx}", "symbol": "ABC", "side": "BUY", "quantity": 20, "price": 106.0, "date": dates[d_idx], "broker": "robinhood"})
        trades.append({"id": f"cs{idx}", "symbol": "ABC", "side": "SELL", "quantity": 20, "price": 95.0, "date": dates[d_idx + 2], "broker": "robinhood"})
        # Immediate post-loss revenge trade oversized (50 shares @ 95 = $4,750 vs ~$2,000 median)
        trades.append({"id": f"tb{idx}", "symbol": "ABC", "side": "BUY", "quantity": 50, "price": 95.0, "date": dates[d_idx + 3], "broker": "robinhood"})
        trades.append({"id": f"ts{idx}", "symbol": "ABC", "side": "SELL", "quantity": 50, "price": 88.0, "date": dates[d_idx + 5], "broker": "robinhood"})

    # 6 calm swing wins (20 shares @ 100 -> 108 = +$160 each)
    for idx, d_idx in enumerate(calm_days):
        trades.append({"id": f"wb{idx}", "symbol": "ABC", "side": "BUY", "quantity": 20, "price": 100.0, "date": dates[d_idx], "broker": "robinhood"})
        trades.append({"id": f"ws{idx}", "symbol": "ABC", "side": "SELL", "quantity": 20, "price": 108.0, "date": dates[d_idx + 7], "broker": "robinhood"})

    autopsy = run_trade_autopsy_sync(trades, ohlcv_map=ohlcv, as_of_date=dates[-1])

    leak_ids = [lk["leak_id"] for lk in autopsy["top_dollar_leaks"]]
    assert "chasing_green_days" in leak_ids
    assert "tilt_post_loss" in leak_ids
    assert "oversized_trades" in leak_ids

    # Chasing bucket stats match exact 0% win rate, 6 trades, -$1,320
    ch = autopsy["behavioral_buckets"]["chasing_green_days"]["chasing"]
    assert ch["n"] == 6
    assert ch["win_rate_pct"] == 0.0
    assert math.isclose(ch["total_pnl_dollars"], -1320.0, abs_tol=1.0)

    # Personal edge should identify Swing 4-15d as the positive SPY-beating horizon
    assert autopsy["personal_edge"]["best_holding_period"] == "swing_4_15d"

    # Pre-Trade Mistake Guard: risky planned trade (chasing + tilt + oversized) -> BLOCK_RECOMMENDED
    risky_eval = evaluate_planned_trade(
        autopsy,
        {
            "symbol": "TSLA",
            "side": "BUY",
            "amount": 5000.0,
            "current_day_change_pct": 6.5,
            "rvol": 2.8,
            "recent_5d_return_pct": 14.0,
            "last_closed_trade_pnl": -350.0,
            "days_since_last_loss": 1,
            "intended_hold_days": 2,
        },
    )
    assert risky_eval["verdict"] in ("high_risk", "block_recommended")
    assert risky_eval["risk_score"] >= 70
    warn_ids = {w["leak_id"] for w in risky_eval["warnings"]}
    assert {"chasing_green_days", "tilt_post_loss", "oversized_trades"}.issubset(warn_ids)
    assert risky_eval["suggested_position_size"] is not None
    assert risky_eval["suggested_position_size"] < 5000.0

    # Pre-Trade Mistake Guard: disciplined planned trade -> CLEAR + edge alignment
    clean_eval = evaluate_planned_trade(
        autopsy,
        {
            "symbol": "NVDA",
            "side": "BUY",
            "amount": 2000.0,
            "current_day_change_pct": -0.8,
            "rvol": 1.0,
            "recent_5d_return_pct": 1.2,
            "last_closed_trade_pnl": 180.0,
            "days_since_last_loss": 12,
            "intended_hold_days": 8,
        },
    )
    assert clean_eval["verdict"] == "clear"
    assert clean_eval["risk_score"] == 0
    assert len(clean_eval["warnings"]) == 0
    assert len(clean_eval["edge_alignments"]) >= 1

    # Markdown renderer produces readable report
    md = render_autopsy_markdown(autopsy)
    assert "Top Dollar Leaks" in md
    assert "Chasing Green Days" in md
    assert "Personal Edge Profile" in md


def test_disposition_bag_holding_and_sell_side_guard():
    """Verify disposition bias detection (winners cut fast, losers bag-held) + SELL guard."""
    dates = _make_business_dates(date(2025, 1, 2), 240)
    spy_bars = _flat_bars(dates, base_price=500.0, daily_return=0.0002)

    overrides = {}
    # 5 winners cut in 3 days (+4% gain) that rally another +15% in 20d post-exit
    win_starts = [20, 35, 50, 65, 80]
    for s in win_starts:
        overrides[s] = {"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0}
        overrides[s + 2] = {"open": 103.5, "high": 104.5, "low": 103.0, "close": 104.0}
        overrides[s + 22] = {"open": 119.0, "high": 120.5, "low": 118.0, "close": 120.0}

    # 5 bag-held losers held 25 trading days (~35 cal days) down -20%, then rebound +15% after capitulation
    loss_starts = [105, 130, 155, 180, 195]
    # Use separate symbols per loser so FIFO doesn't overlap across concurrent holds
    ohlcv = {
        "SPY": OHLCVSeries.from_bars("SPY", spy_bars),
        "WIN": OHLCVSeries.from_bars("WIN", _flat_bars(dates, base_price=100.0, overrides=overrides)),
    }
    trades = []
    for idx, s in enumerate(win_starts):
        trades.append({"id": f"wb{idx}", "symbol": "WIN", "side": "BUY", "quantity": 50, "price": 100.0, "date": dates[s], "broker": "snaptrade"})
        trades.append({"id": f"ws{idx}", "symbol": "WIN", "side": "SELL", "quantity": -50, "price": 104.0, "date": dates[s + 2], "broker": "snaptrade"})

    for idx, s in enumerate(loss_starts):
        sym = f"BAG{idx}"
        ov = {
            s: {"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0},
            s + 12: {"open": 76.0, "high": 78.0, "low": 74.0, "close": 76.0},
            s + 22: {"open": 80.0, "high": 81.0, "low": 79.0, "close": 80.0},
            s + 27: {"open": 88.0, "high": 89.0, "low": 87.0, "close": 88.0},  # +10% 5d rebound!
            s + 42: {"open": 94.0, "high": 95.0, "low": 93.0, "close": 94.0} if s + 42 < len(dates) else {},
        }
        ov = {k: v for k, v in ov.items() if k < len(dates) and v}
        ohlcv[sym] = OHLCVSeries.from_bars(sym, _flat_bars(dates, base_price=100.0, overrides=ov))
        trades.append({"id": f"lb{idx}", "symbol": sym, "side": "BUY", "quantity": 50, "price": 100.0, "date": dates[s], "broker": "snaptrade"})
        trades.append({"id": f"ls{idx}", "symbol": sym, "side": "SELL", "quantity": -50, "price": 80.0, "date": dates[s + 22], "broker": "snaptrade"})

    autopsy = run_trade_autopsy_sync(trades, ohlcv_map=ohlcv, as_of_date=dates[-1])
    disp = autopsy["behavioral_buckets"]["disposition_effect"]
    assert disp["has_disposition_bias"] is True
    assert disp["loser_avg_hold_days"] > disp["winner_avg_hold_days"] * 3
    assert disp["payoff_ratio"] < 0.5
    assert disp["estimated_stop_cap_savings_dollars"] > 2000.0

    leak_ids = [lk["leak_id"] for lk in autopsy["top_dollar_leaks"]]
    assert "disposition_bag_holding" in leak_ids
    assert "panic_selling_bottoms" in leak_ids

    # SELL-side guard warns on panic selling a sharp red dip
    sell_panic = evaluate_planned_trade(
        autopsy,
        {
            "symbol": "NVDA",
            "side": "SELL",
            "amount": 4000.0,
            "current_day_change_pct": -5.5,
            "open_unrealized_return_pct": -12.0,
        },
    )
    assert any(w["leak_id"] == "panic_selling_bottoms" for w in sell_panic["warnings"])


def test_guard_does_not_cry_wolf_for_profitable_momentum_trader():
    """If a user actually MAKES money buying >4% breakouts, Mistake Guard must stay CLEAR."""
    dates = _make_business_dates(date(2025, 1, 2), 120)
    spy_bars = _flat_bars(dates, base_price=500.0)

    ov = {}
    entries = [25, 40, 55, 70, 85, 100]
    for e in entries:
        ov[e - 1] = {"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0}
        ov[e] = {"open": 104.5, "high": 106.0, "low": 104.0, "close": 105.5, "volume": 3_000_000}
        ov[e + 5] = {"open": 115.0, "high": 117.0, "low": 114.0, "close": 116.0}

    ohlcv = {
        "SPY": OHLCVSeries.from_bars("SPY", spy_bars),
        "MOM": OHLCVSeries.from_bars("MOM", _flat_bars(dates, base_price=100.0, overrides=ov)),
    }
    trades = []
    for idx, e in enumerate(entries):
        trades.append({"id": f"mb{idx}", "symbol": "MOM", "side": "BUY", "quantity": 30, "price": 105.5, "date": dates[e], "broker": "robinhood"})
        trades.append({"id": f"ms{idx}", "symbol": "MOM", "side": "SELL", "quantity": 30, "price": 116.0, "date": dates[e + 5], "broker": "robinhood"})

    autopsy = run_trade_autopsy_sync(trades, ohlcv_map=ohlcv, as_of_date=dates[-1])
    assert autopsy["behavioral_buckets"]["chasing_green_days"]["chasing"]["win_rate_pct"] == 100.0
    assert len(autopsy["top_dollar_leaks"]) == 0

    eval_res = evaluate_planned_trade(
        autopsy,
        {
            "symbol": "PLTR",
            "side": "BUY",
            "amount": 3200.0,
            "current_day_change_pct": 6.2,
            "rvol": 2.6,
            "recent_5d_return_pct": 12.0,
        },
    )
    assert eval_res["verdict"] == "clear"
    assert eval_res["risk_score"] == 0
    assert len(eval_res["warnings"]) == 0


def test_same_day_trade_and_open_lot_mark_to_market():
    """Verify same-day SPY intraday alpha and mark-to-market of still-open lots."""
    dates = _make_business_dates(date(2025, 1, 2), 40)
    spy_ov = {
        25: {"open": 500.0, "high": 506.0, "low": 499.0, "close": 505.0},  # +1.0% intraday
        39: {"open": 519.0, "high": 521.0, "low": 518.0, "close": 520.0},  # +4.0% from idx 25 close (505 -> 520 is +2.97%)
    }
    xyz_ov = {
        25: {"open": 100.0, "high": 104.0, "low": 99.0, "close": 103.0},
        39: {"open": 114.0, "high": 116.0, "low": 113.0, "close": 115.0},
    }
    ohlcv = {
        "SPY": OHLCVSeries.from_bars("SPY", _flat_bars(dates, base_price=500.0, overrides=spy_ov)),
        "XYZ": OHLCVSeries.from_bars("XYZ", _flat_bars(dates, base_price=100.0, overrides=xyz_ov)),
    }
    trades = [
        # Same-day round-trip (50 shares @ 100 -> 103 = +3.0% vs SPY intraday +1.0% => +2.0% alpha)
        {"id": "d1", "symbol": "XYZ", "side": "BUY", "quantity": 50, "price": 100.0, "date": f"{dates[25]}T14:35:00Z", "broker": "robinhood"},
        {"id": "d2", "symbol": "XYZ", "side": "SELL", "quantity": 50, "price": 103.0, "date": f"{dates[25]}T19:45:00Z", "broker": "robinhood"},
        # Still-open lot: 20 shares @ 100 on idx 25 -> marked at 115 on idx 39 (+$300 unrealized, +15%)
        {"id": "o1", "symbol": "XYZ", "side": "BUY", "quantity": 20, "price": 100.0, "date": f"{dates[25]}T19:50:00Z", "broker": "robinhood"},
    ]

    autopsy = run_trade_autopsy_sync(trades, ohlcv_map=ohlcv, as_of_date=dates[39])
    assert autopsy["summary"]["closed_trade_count"] == 1
    assert autopsy["summary"]["open_lot_count"] == 1
    ct = autopsy["closed_trades"][0]
    assert ct["holding_days"] == 0
    assert math.isclose(ct["spy_return_pct"], 1.0, abs_tol=0.02)
    assert math.isclose(ct["alpha_pct"], 2.0, abs_tol=0.05)

    op = autopsy["open_positions"][0]
    assert op["symbol"] == "XYZ"
    assert op["current_price"] == 115.0
    assert math.isclose(op["unrealized_pnl_dollars"], 300.0, abs_tol=0.5)
    assert math.isclose(op["unrealized_return_pct"], 15.0, abs_tol=0.1)
