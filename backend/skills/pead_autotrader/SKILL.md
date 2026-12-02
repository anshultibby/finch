---
name: pead_autotrader
description: "Run Finch's trained, walk-forward-validated Post-Earnings Drift model (Model B2: Calibrated HGB +2R Target) on the user's connected Robinhood Agentic MCP account. Scans reaction-day earnings near 3:35-3:55 PM ET, enforces SPY uptrend + Small/Mid-Liquid capacity-gap + Top-10% probability gates, sizes strictly by ATR risk, logs every pick to Finch's live scorecard, and manages resting -1.5x ATR stops, +3.0x ATR targets, and 15-trading-day time exits."
metadata:
  emoji: "⚡"
  category: trading
  is_system: true
  auto_on: true
  requires:
    env:
      - ROBINHOOD_MCP_TOKEN
    bins: []
---

# PEAD Catalyst Drift (Model B2) — Robinhood MCP Auto-Trader

This skill hands off Finch's trained, 14-quarter walk-forward-validated **Catalyst Drift Model B2** (`backend/ml/catalyst_drift/`) directly to the **Robinhood Agentic MCP** account.

## Why these exact rules exist (empirical OOS proof, 2023Q3–2026Q4, N = 3,765)

- **Naive earnings beats lose to SPY** (`-0.42%` net 20 bps). Do NOT improvise picks outside the model.
- **Model B2 Top-10% (`passes_target_top10_cutoff=True`)** delivered **`+0.86%` avg alpha** overall (`N=322, Sharpe +0.94`), and **`+2.00%` net alpha** (`37.6%` +2R hit rate, `Sharpe +1.17`, `p = 0.0198`) in **Small-Liquid (`$2M–$25M/day`)**. Mega-caps (`>$150M/day`) were flat (`+0.04%`).
- **Regime gate matters:** SPY 20-day uptrend (`spy_ret_20d >= 0%`) produced **`+1.24%` alpha**; SPY pullbacks (`< 0%`) were flat (`-0.01%`).
- **Entry timing matters:** Entering near the **reaction-day close (3:45–4:00 PM ET)** beats waiting for the next morning's open by ~`0.4–0.5%` per trade.

## Imports

```python
import json, math, os
from datetime import date, datetime
from zoneinfo import ZoneInfo

from skills.finch_api.scripts import (
    scan_catalyst_model,
    get_catalyst_model_scorecard,
    propose_idea,
    request_trade_approval,
    report_insight,
    schedule_job,
)
from skills.robinhood.scripts.trading import (
    connection_status,
    portfolio_snapshot,
    get_quotes,
    get_orders,
    review_order,
    place_order,
    cancel_order,
)
```

## Persistent position ledger (your cross-run memory)

Keep active Model B2 positions in `/home/user/store/pead_autotrader/positions.json`:

```json
{
  "positions": {
    "TICKER": {
      "symbol": "TICKER",
      "entry_date": "2026-12-02",
      "entry_price": 15.78,
      "shares": 30,
      "stop": 14.91,
      "target": 17.52,
      "atr14": 0.58,
      "p_hit_target": 0.312,
      "liquidity_tier": "Small-Liquid ($2M-$25M)",
      "stop_order_id": null,
      "horizon_days": 15,
      "sessions_held": 0,
      "idea_id": "..."
    }
  },
  "closed": []
}
```

## Step-by-step execution protocol

### Step 1 — Clock & Robinhood MCP check
1. Check `datetime.now(ZoneInfo("America/New_York"))`. If weekend or market holiday (check via `skills.day_trading.scripts.clock.session()`), exit immediately.
2. Call `st = connection_status()`. If `not st["connected"]`, log a one-line note via `report_insight` ("Robinhood not connected — PEAD run skipped") and stop.
3. Grab `acct = st["agentic_account"]`, call `snap = portfolio_snapshot()`, and fetch `open_orders = get_orders(acct, state="open")` (or `"queued"` / `"confirmed"`).
4. Note **settled buying power** and **total equity** from `snap["portfolio"]` — never guess from memory. Cash accounts only support longs and settled funds.

### Step 2 — EXITS BEFORE ENTRIES (reconcile & protect existing PEAD positions)
Load `/home/user/store/pead_autotrader/positions.json` and reconcile against live Robinhood positions:
1. If a tracked symbol is no longer held at Robinhood (stopped out or closed manually), move it to `"closed"` in `positions.json` and log a `report_insight`.
2. For each STILL-OPEN PEAD position:
   - Fetch its live quote via `get_quotes([sym])`.
   - Count trading sessions elapsed since `entry_date` (excluding weekends/holidays).
   - **Rule A — Take profit at `+3.0x ATR` target:** If live price `>= pos["target"]`, cancel any resting stop order (`cancel_order`) first (Robinhood has no OCO/bracket — NEVER leave a stop AND sell order open simultaneously!), then `review_order` and sell to close (direct `place_order` if risk-reducing & `auto_execute` enabled, else `request_trade_approval`).
   - **Rule B — 15-trading-day time stop:** If `sessions_held >= 15`, cancel any resting stop order first, then sell to close at market.
   - **Rule C — Ensure resting protective stop:** If neither target nor time-stop triggered and NO resting `stop` sell order exists at Robinhood for `pos["shares"]` at `pos["stop"]`, place a resting `stop` sell order (`type="stop", stop_price=f"{pos['stop']:.2f}", quantity=str(pos["shares"]), time_in_force="gtc"` if supported, else `"gfd"`) immediately! Never leave an open PEAD position unprotected.

### Step 3 — Run trained Model B2 & check regime gate
Call:
```python
scan = scan_catalyst_model(days_back=2, top_n=25, only_beats=True, liquidity_focus=LIQUIDITY_FOCUS, refresh=True)
```
1. Inspect `scan["regime"]`:
   - If `require_spy_uptrend` is True and `scan["regime"].get("spy_uptrend") is False`:
     - Do **NOT** open new long positions.
     - Log via `report_insight("Model B2 stood down — SPY pullback regime", body=..., alert=False)` and stop.
2. Inspect `scan["qualifying_candidates"]` (strictly filtered to `passes_target_top10_cutoff == True` and matching `liquidity_focus`).
   - Also prefer candidates whose `rx_date` is **today** (or yesterday if entering near open after an overnight run).
   - Skip any symbol already held in Robinhood or already in `positions.json`.
   - If `qualifying_candidates` is empty (expected outside the 4 earnings seasons!), report one concise line and stop — **do not force trades on quiet days**.

### Step 4 — Log to Scorecard, Size Strictly by ATR, and Execute via Robinhood MCP
Respect `max_open_positions` (stop adding once open PEAD count reaches the cap). For each qualifying candidate (highest `p_hit_target` first, preferring Small-Liquid over Mid-Liquid):

1. **Always record on Finch's live scorecard** using `propose_idea(**cand["idea_create_payload"])` so every Model B2 call is deterministically graded against SPY in `trade_ideas.py`.
2. **Fetch live quote** via `get_quotes([sym])` to confirm current price `live_px` hasn't blown past `target` or fallen below `stop`.
3. **Compute fixed-risk position size:**
   ```python
   risk_per_share = max(live_px - stop, 0.01)
   risk_dollars = equity * (risk_pct / 100.0)
   shares_by_risk = math.floor(risk_dollars / risk_per_share)
   shares_by_cap = math.floor(min(max_trade_dollars, settled_buying_power * 0.95) / live_px)
   shares = min(shares_by_risk, shares_by_cap)
   ```
   - Use **whole shares** (`quantity=str(shares)`) so you can attach a resting protective stop order immediately (`dollar_amount` orders can create fractional shares that complicate stops). If `shares < 1`, skip the symbol and note why.
4. **Simulate first:**
   ```python
   preview = review_order(account_number=acct, symbol=sym, side="buy", type="market", quantity=str(shares))
   ```
   If `preview` shows any blocking alert (insufficient settled funds, halted, untradeable), skip cleanly.
5. **Execute per user's mandate:**
   - **If `EXECUTION MODE: LIVE AUTO-EXECUTE`:**
     - Call `place_order(account_number=acct, symbol=sym, side="buy", type="market", quantity=str(shares))`.
     - Record the position in `/home/user/store/pead_autotrader/positions.json`.
     - Immediately check if filled; if filled, place the resting protective stop (`side="sell", type="stop", stop_price=f"{stop:.2f}", quantity=str(shares)`). If not yet filled, schedule a one-off check in 5 minutes (`schedule_job(in_minutes=5, ...)`) to attach the resting stop.
   - **If `EXECUTION MODE: APPROVAL REQUIRED`:**
     - Call `request_trade_approval(...)` with exact symbol, shares, entry, `-1.5x ATR` stop, `+3.0x ATR` target, calibrated `P(+2R)`, and Model B2 top feature drivers.

### Step 5 — Report cleanly
End with a concise `report_insight(...)` summarizing:
- SPY 20d regime (`+X.X%` OPEN vs Pullback)
- Open PEAD positions checked / exited / stops verified
- Candidates scanned & any new orders placed or sent for approval (set `alert=True` only on fills, exits, or approval requests; `alert=False` on quiet stand-down days).
