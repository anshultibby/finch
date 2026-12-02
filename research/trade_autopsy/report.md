# Engine 1: The 60-Second Brokerage Trade Autopsy & Personal Mistake Guard

**Status:** Built & empirically validated against real 2024–2026 FMP daily market prices and anonymized real Finch brokerage transactions.

**Owned Files:**
- Core reusable service: [trade_autopsy.py](file:///Users/anshul/code/finch/backend/services/trade_autopsy.py)
- Unit tests: [test_trade_autopsy.py](file:///Users/anshul/code/finch/research/trade_autopsy/test_trade_autopsy.py)
- Real-price empirical benchmark: [validate.py](file:///Users/anshul/code/finch/research/trade_autopsy/validate.py)
- Raw validation metrics artifact: [validation_results.json](file:///Users/anshul/code/finch/research/trade_autopsy/validation_results.json)

---

## 1. Architecture

```mermaid
flowchart LR
    A["Unified Trades (Robinhood MCP / SnapTrade DB)"] --> B["normalize_trades() & reconstruct_fifo_trades()"]
    B --> C["Closed Round-Trips + Open Lots + Unmatched Sells"]
    D["MarketDataStore (FMP stable -> FMP v3 -> Polygon, Mem + Disk Cache)"] --> E["enrich_closed_trades() & mark_open_lots()"]
    C --> E
    E --> F["analyze_behavioral_buckets() (6 Axes + Welch t-test + Bootstrap 95% CI)"]
    F --> G["Ranked Top Dollar Leaks & Personal Edge Profile"]
    G --> H["evaluate_planned_trade() (Pre-Trade Mistake Guard)"]
    G --> I["render_autopsy_markdown() (Chat / Email / UI)"]
```

### Key Design Decisions & Production Edge Cases Handled
1. **FIFO Reconstruction (`normalize_trades` + `reconstruct_fifo_trades`):**
   - Accepts the exact unified trade shape from [recent_trades.py](file:///Users/anshul/code/finch/backend/services/recent_trades.py) (`{id, symbol, side, quantity, price, amount, date, broker}` plus optional `fee`).
   - **Real SnapTrade edge case caught on DB inspection:** SnapTrade stores `SELL` quantities as **negative** floats (e.g., `quantity = -10.0`), which `map_snaptrade_transaction` preserves verbatim. `normalize_trades` normalizes `abs(quantity)` and `abs(amount)` so SnapTrade sells match cleanly.
   - **Deterministic same-day ordering:** Sorts chronologically by `(utc_timestamp, 0 if BUY else 1, id)` so same-day day-trades pair properly even when timestamps only carry date precision.
   - **Pre-window unmatched sells:** Tracks shares sold without a prior in-window `BUY` in `unmatched_sells` rather than fabricating synthetic short losses.
   - **Partial-lot fee proration & Open-Lot Mark-to-Market:** Prorates buy/sell fees per matched share and marks all remaining open FIFO lots to the latest daily close with unrealized P&L, MFE/MAE, and SPY alpha.

2. **Market-Context Enrichment (`MarketDataStore` + `enrich_closed_trades`):**
   - Concurrent `httpx.AsyncClient` (`Semaphore(8)`) with 2-tier caching: in-memory TTL cache (6h) + persistent disk JSON cache (24h). Primary feed: FMP `/stable/historical-price-eod/full`, with automatic fallback to FMP `/api/v3/historical-price-full/{symbol}` and Polygon `/v2/aggs/ticker/{symbol}/range/1/day/...`.
   - Pads OHLCV history by **-45 calendar days** before earliest entry (ensuring full 20d avg volume and 5d pre-entry run-up without lookahead) and **+35 calendar days** after latest exit (for +5d and +20d post-exit drift).
   - Computes per trade: `entry_day_gap_pct`, `entry_day_intraday_pct`, `entry_day_change_pct`, `entry_vs_prev_close_pct`, `entry_rvol` (vs prior 20d avg volume), `pre_entry_5d_return_pct`, `mfe_pct`, `mae_pct`, `profit_capture_ratio`, exact-window `spy_return_pct` (using SPY intraday open-to-close on 0-day trades, close-to-close on multi-day trades), `alpha_pct`, `alpha_dollars`, `post_exit_5d_return_pct`, `post_exit_20d_return_pct`, `size_vs_median`, `days_since_last_loss` (in trading days), `consecutive_prior_losses`, and `same_symbol_revenge`.
   - Holding periods (`intraday_short` 0–3d, `swing_4_15d` 4–15d, `position_15d_plus` >15d) are classified by **actual trading sessions held** when OHLCV is available (preventing a Thursday→Monday 2-session trade from being misclassified as a 4-day swing).

3. **Statistical Rigor & Leak Attribution (`analyze_behavioral_buckets`):**
   - Every behavioral bucket reports `n`, `win_rate_pct`, `total_pnl_dollars`, `avg_return_pct`, `median_return_pct`, `avg_alpha_pct`, `total_alpha_dollars`, **deterministic bootstrap 95% CIs** (`n_boot=1500, seed=42`), **one-sample t-test vs 0**, **Welch's two-sample t-test vs complement**, and calibrated confidence tiers (`insufficient` for `n < 5`, `low`, `moderate`, `high` for `n >= 10, p < 0.05`) with explicit human-readable `confidence_note`.
   - Evaluates 6 axes: **Chasing Green Days** (`> +4%` day / `> +10%` 5d run-up), **Tilt / Post-Loss Entries** (`<= 3` trading days after realized loss + oversized/same-symbol sub-buckets), **Disposition Effect** (winner vs loser hold ratio, Mann-Whitney U test, payoff ratio, and counterfactual `-8%` stop-cap savings on bag-held losers), **Holding-Period Edge**, **Sizing Discipline** (`>1.5×` median, equal-weight counterfactual `sizing_alpha_dollars`, Spearman size-return correlation), and **Exit Timing** (panic-sold bottoms rebounding `>= +5%` in 5d or `>= +10%` in 20d, early winner cuts, and good stops).
   - Filters out immaterial noise (`<$25` realized loss AND `<$50` alpha drag) before ranking `top_dollar_leaks`.

4. **Pre-Trade Mistake Guard (`evaluate_planned_trade`):**
   - Evaluates any planned `BUY` or `SELL` strictly against **that specific user's** losing buckets and profitable edge (never fires generic warnings on behaviors where the user actually makes money).
   - Returns `risk_score` (0–100), `verdict` (`clear`, `caution`, `high_risk`, `block_recommended`), structured `warnings` with exact historical win rate / dollar drag / sample size / suggested adjustments, `edge_alignments`, and `suggested_position_size`.

---

## 2. Unit Test Results

Executed via `backend/venv/bin/python -m pytest research/trade_autopsy/test_trade_autopsy.py -v`:

| Test Case | Verified Behavior | Result |
|---|---|---|
| `test_fifo_lot_matching_negative_sell_and_unmatched` | Multi-lot FIFO matching, negative SnapTrade SELL qty normalization, fee proration, zero-price skip, open lot + unmatched sell separation | **PASSED** |
| `test_spy_alpha_mfe_mae_rvol_and_post_exit_math` | Exact gap%, intraday%, 3× RVOL, +12% 5d run-up, MFE/MAE, SPY alpha (% & $), +5d/+20d post-exit drift, strict JSON serializability (`allow_nan=False`) | **PASSED** |
| `test_leak_attribution_and_pre_trade_guard_personalization` | Chasing + Tilt + Oversized leak attribution, Personal Edge (`swing_4_15d`), Mistake Guard `block_recommended` + size reduction on risky order vs `clear` + edge alignment on clean order, Markdown render | **PASSED** |
| `test_disposition_bag_holding_and_sell_side_guard` | Disposition hold asymmetry (`>3×`), payoff ratio `<0.5`, stop-cap savings `>$2k`, panic-sold bottoms leak, SELL-side panic warning | **PASSED** |
| `test_guard_does_not_cry_wolf_for_profitable_momentum_trader` | Profitable >4% breakout trader gets `0` leaks and `clear (0/100)` when proposing another +6.2% high-RVOL breakout | **PASSED** |
| `test_same_day_trade_and_open_lot_mark_to_market` | Same-day SPY intraday open-to-close alpha math and still-open lot mark-to-market unrealized P&L | **PASSED** |

**Summary:** **6/6 passed in 0.45s, 0 warnings.**

---

## 3. Real-Price Latency & Cache Performance

Measured on real **2024-01-02 to 2026-11-30** FMP daily OHLCV (730+ trading sessions per ticker):

| Workload | Symbols | Cold Latency | Disk-Cache Latency | In-Memory Latency | FMP Load Rate |
|---|---:|---:|---:|---:|---:|
| 16-Ticker Validation Universe (OHLCV fetch) | 16 | **709.1 ms** | **18.6 ms** (38× faster) | **11.0 ms** (64× faster) | 16/16 (100%) |
| Real Brokerage User A (915 DB txns → 548 closed + 108 open) | 79 | **2,944.4 ms** *(1,571.8 ms OHLCV)* | — | **1,432.4 ms** *(DB + compute)* | 79/79 (100%) |
| Real Brokerage User B (94 DB txns → 17 closed + 10 open) | 27 | **2,320.2 ms** *(1,194.3 ms OHLCV)* | — | **1,051.1 ms** *(DB + compute)* | 27/27 (100%) |

Even on a heavy **915-transaction / 79-symbol** real brokerage ledger with cold cache, the full end-to-end autopsy finishes in **2.94 seconds** — **20× faster** than the 60-second budget.

---

## 4. Empirical Validation Across 3 Real-Price Trader Personas (2024–2026)

All fills across all 3 personas use **real FMP 2024–2026 daily OHLCV prices** across 15 active retail equities (`NVDA, TSLA, META, AMD, PLTR, AAPL, MSFT, AMZN, COIN, MSTR, NFLX, GOOGL, AVGO, SMCI, JPM`) benchmarked against real `SPY`.

| Metric | Persona A: Chaser / Tilt Trader | Persona B: Disposition / Bag-Holder | Persona C: Disciplined Swing Trader |
|---|---:|---:|---:|
| Closed Round-Trips (`n`) | 46 (+2 open) | 42 | 48 |
| Realized P&L | **-$4,456.22** | **-$6,174.15** | **+$6,080.74** |
| Win Rate | 37.0% | 57.1% *(disposition trap)* | 62.5% |
| Profit Factor | 0.40 | 0.46 | **2.34** |
| Avg Return % (95% CI) | -2.66% `[-4.86, -0.45]` | -3.68% `[-6.77, -0.52]` | **+2.53%** `[+0.34, +5.12]` |
| Avg SPY Alpha % / Total Alpha $ | **-2.93%** / **-$5,004.39** | **-3.68%** / **-$6,182.19** | **+1.42%** / **+$3,398.63** |
| Winner vs Loser Hold Days | 11.5d vs 3.8d (0.33×) | **4.7d vs 59.8d (12.71×, p<0.0001)** | 19.4d vs 13.4d (0.69×) |
| Payoff Ratio (Avg Win / Avg Loss) | 0.68 | **0.34** | **1.40** |
| Sizing Alpha vs Equal-Weight | **-$1,398.75** | -$0.01 | $0.00 |
| Top Identified Leaks | Intraday 1–3d (-$5,555), Panic Bottoms (-$4,611), Tilt (-$2,694), Oversized (-$2,694), Chasing (-$2,293, p=0.015) | **Bag-Holding Losers (-$11,382; -8% stop saves ~$5,622)**, Position 15d+ (-$11,382), Panic Bottoms (-$3,658) | Tight-stop rebounds only (-$1,795, low conf) |
| Identified Personal Edge | `Swing 4–15d` (+2.59% alpha, +$778, 100% WR) | `Intraday 1–3d` (+3.32% alpha, +$1,991) | `Swing 4–15d` (+1.79% alpha, +$4,038), `Non-Chasing` (+1.42%), `Calm` (+1.42%) |
| **Guard: Chase+Tilt+2× Size BUY** | **`block_recommended` (100/100)** — 4 warnings, size cut to $1,250 | **`clear` (0/100)** — 0 false positives | **`clear` (0/100)** — 0 false positives |
| **Guard: Calm 1× Swing BUY** | **`clear` (0/100)** — 1 edge alignment | **`clear` (0/100)** — 1 edge alignment | **`clear` (0/100)** — 3 edge alignments |
| **Guard: Red-Day Panic SELL** | **`caution` (25/100)** — `panic_selling_bottoms` | **`caution` (25/100)** — `panic_selling_bottoms` | **`caution` (25/100)** — `panic_selling_bottoms` |

**Takeaway:** The engine cleanly separates all three archetypes — catching Chasing/Tilt/Sizing leaks on Persona A, catching the 12.7× Disposition hold asymmetry on Persona B despite a deceptively high 57.1% win rate, and validating Persona C's positive SPY alpha without firing false-positive pre-trade blocks.

---

## 5. Anonymized Validation on Real Finch DB Brokerage Transactions

Local DB check confirmed 2 real users with synced SnapTrade `Transaction` rows (823 BUY/SELL rows across 2 accounts; 100% US equities in USD). Both accounts were evaluated via `run_trade_autopsy_for_user(..., source="db")` with all identifiers, account metadata, and individual tickers stripped:

| Anonymized Account | Raw DB Txns | Closed / Open / Unmatched Sells | Realized P&L | Win Rate | Avg SPY Alpha / Total Alpha $ | Key Findings & Guard Behavior |
|---|---:|---|---:|---:|---:|---|
| **Real Brokerage User A** | 915 *(729 in initial sample window, 915 total)* | **548** closed / **108** open / **52** pre-window sells (79/79 symbols loaded in 1.57s) | **+$258,762.08** *(+$72.8k unreal.)* | **70.6%** | **+22.10%** / **+$197,028.43** (`p < 0.0001`) | Strong overall stock-picker (`Position 15d+`: +28.26% alpha, n=329; `Calm entries`: +29.73% alpha, n=332), yet still exposed **two real behavioral drags**: (1) **40 bag-held losers >=80d cost -$73,988** (capping at -8% would have saved ~$54,615), and (2) **negative sizing alpha (-$103,998 vs equal-weight, Spearman ρ = -0.318)** — smaller/normal bets outperformed larger bets (+34.43% vs smaller alpha on oversized). Guard stayed **`clear` (0/100)** on chasing/tilt test because this user historically *profits* on high-momentum entries (+27.64% avg return). |
| **Real Brokerage User B** | 94 | **17** closed / **10** open / **56** pre-window sells (27/27 symbols loaded in 1.19s) | **+$21,469.28** *(-$24.9k unreal.)* | **64.7%** | **+25.45%** / **+$20,309.32** (`p = 0.0211`) | Cleanly separated 56 pre-window sells without corrupting P&L. `Position 15d+` drove all alpha (+75.05% avg alpha, n=6, +$20.2k), while `Intraday 1–3d` (n=10, 40% WR, -1.93% avg alpha) had slight negative expectancy. Materiality filter suppressed sub-$1 noise leaks; Guard returned **`caution` (25/100)** specifically on a 2-day short-term planned buy (`holding_period_intraday_short`). |

---

## 6. Sample Autopsy Output (Real-Price Persona A)

### Markdown Summary (`render_autopsy_markdown`)
```markdown
# 60-Second Trade Autopsy — Persona A: Chaser / Tilt Trader

- **Closed Round-Trips:** 46 (Open lots: 2, Unmatched pre-window sells: 0)
- **Realized P&L:** $-4,456.22 | **Win Rate:** 37.0% | **Profit Factor:** 0.4
- **Benchmark (SPY) Alpha:** -2.93% avg/trade ($-5,004.39 total $ alpha)
- **Avg Hold:** 6.6d | **Median Size:** $2,500.01

## Top Dollar Leaks
1. **Intraday / 1–3d Trades** — Stopping Intraday / 1–3d Trades would have saved ~$5,555 (15% win rate, n=34, avg return -4.89%) _(confidence: high)_
   - Rule: Reduce or eliminate Intraday / 1–3d trades and shift capital to your higher-alpha holding window.
2. **Panic-Selling Local Bottoms** — 17 losing exits rebounded >=+5% (5d) or >=+10% (20d) right after you sold (-$4,611 realized; ~$16,823 rebound missed) _(confidence: low)_
   - Rule: Before selling a sharp red move, check whether your thesis actually broke vs routine volatility.
3. **Tilt / Post-Loss Entries** — Stopping Tilt / Post-Loss Entries would have saved ~$2,694 (19% win rate, n=16, avg return -3.24%) _(confidence: low)_
   - Rule: Enforce a 3-trading-day cooldown (or 50% size cap) immediately after closing a losing trade.
4. **Oversized Positions (>1.5× Median)** — Stopping Oversized Positions (>1.5× Median) would have saved ~$2,694 (19% win rate, n=16, avg return -3.24%) _(confidence: low)_
   - Rule: Cap single-trade size near your $2,500 median (<=1.5×) until edge on high-conviction bets improves.
5. **Chasing Green Days** — Stopping Chasing Green Days would have saved ~$2,293 (17% win rate, n=24, avg return -4.31%) _(confidence: high)_
   - Rule: Avoid buying stocks already up >4% on the day or >10% over the prior 5 sessions; wait for a pullback or halve size.

## Personal Edge Profile (Where You Beat SPY)
- **Swing 4–15d Holding Window** — Swing 4–15d trades beat SPY by +2.59% avg (+$778 alpha, 100% win rate, n=12)
```

### Pre-Trade Mistake Guard JSON (`evaluate_planned_trade`)
```json
{
  "symbol": "TSLA",
  "side": "BUY",
  "amount": 5000.02,
  "risk_score": 100,
  "verdict": "block_recommended",
  "warnings": [
    {
      "leak_id": "chasing_green_days",
      "severity": "high",
      "title": "Chasing Green Days",
      "message": "Matches your Chasing Green Days leak (up +6.4% today, up +13.5% over 5d, 2.7× RVOL): 17% win rate, -$2,293 historical drag across 24 trades (vs 59% win rate on non-chasing entries).",
      "historical_win_rate_pct": 16.7,
      "historical_dollar_drag": 2293.09,
      "historical_avg_alpha_pct": -4.21,
      "sample_size": 24,
      "confidence_level": "high",
      "suggested_adjustment": "Wait for a pullback toward prior close or cut initial size by 50%."
    },
    {
      "leak_id": "tilt_post_loss",
      "severity": "high",
      "title": "Post-Loss Tilt Risk",
      "message": "Matches your Tilt / Post-Loss leak (1d after last loss, last closed trade -380, oversized while on tilt): 19% win rate, -$2,694 historical drag across 16 post-loss trades.",
      "historical_win_rate_pct": 18.8,
      "historical_dollar_drag": 2693.91,
      "historical_avg_alpha_pct": -3.78,
      "sample_size": 16,
      "confidence_level": "low",
      "suggested_adjustment": "Wait until 3 trading days after your last loss or cut size to 50% of median."
    }
  ],
  "edge_alignments": [],
  "suggested_position_size": 1250.01,
  "summary": "BLOCK RECOMMENDED (100/100): BUY TSLA matches 4 personal leak(s) — Chasing Green Days, Post-Loss Tilt Risk."
}
```

---

## 7. Integration Notes for Finch

1. **FastAPI Router (`GET /api/portfolio/trade-autopsy` & `POST /api/portfolio/mistake-guard`):**
   - Call `await run_trade_autopsy_for_user(user_id, limit=500, source="auto")` (or `source="db"` for full SnapTrade history when a user has both Robinhood + historical SnapTrade sync rows).
   - Cache the resulting JSON per `user_id` (e.g., in `TradeAnalytics` or `StoreFile` `store/profile/trade_autopsy.json`, invalidated whenever a new transaction syncs or once per 24h) so `evaluate_planned_trade(cached_autopsy, planned_trade)` executes in **< 1 ms** synchronously before any order!
2. **Pre-Trade Hook (Robinhood Agentic MCP & `PendingTrade` Staging):**
   - Before staging a `PendingTrade` or presenting an order confirmation card, enrich the proposed ticker with today's live quote (`current_day_change_pct`, `rvol`, `recent_5d_return_pct` via `services.monitoring.inputs.batch_quotes`) and call `evaluate_planned_trade(autopsy, planned_trade)`.
   - Surface `warnings`, `suggested_position_size`, and `edge_alignments` directly inside the order preview / approval email (`PendingTrade.summary`).
3. **Memory Store & Thesis Integration:**
   - `run_trade_autopsy_for_user` already pulls `services.theses.list_theses(user_id)` and emits `thesis_coverage` (`open_symbols_missing_thesis`), allowing Finch's onboarding/digest flow to prompt users to write invalidation theses for open positions — directly addressing the `disposition_bag_holding` and `panic_selling_bottoms` leaks.
4. **Agent Tool Exposure:**
   - Expose `render_autopsy_markdown(autopsy)` + `top_dollar_leaks` to Finch's chat agent via `finch_api` so users can ask *"What are my biggest trading mistakes this year?"* or *"Should I buy NVDA up +6% right now?"* and get grounded, quantified answers from their own brokerage ledger in <3 seconds.
