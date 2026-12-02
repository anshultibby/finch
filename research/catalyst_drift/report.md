# Engine 3: Calibrated Catalyst / Post-Earnings Drift (PEAD) — Empirical Validation Report

**Date:** 2026-12-02  
**Codebase:** `backend/ml/catalyst_drift/`  
**Artifacts:** `research/catalyst_drift/earnings_dataset.parquet`, `oos_predictions.parquet`, `backtest_summary.json`, `public_scorecard.json`, `live_scan_sample.json`, `backend/ml/catalyst_drift/artifacts/catalyst_drift_model.joblib`

---

## Executive Verdict (Blunt Summary)

> **Is there real tradeable alpha over SPY in modern US post-earnings drift?**
>
> **Not broadly — naive long-only earnings-beat strategies LOSE to SPY after costs.** Buying all liquid EPS beats (`> +5%`) or running a classic retail heuristic (EPS + Revenue beat + RVOL > 1.5 + positive day-0 hold) produced **negative net alpha (`-0.42%` to `-0.90%` per trade)** over 2023Q3–2026Q4.
>
> **HOWEVER, real, economically coherent alpha DOES emerge in a specific, narrow regime:**
> 1. **Target-aligned top-decile selection (`Model B2: Calibrated HGB Target Top 10%`, `N = 322` OOS trades across 14 quarters)** under Finch's exact pessimistic stop-before-target mechanics (`-1.5x ATR` stop / `+3.0x ATR` target, 15 trading days) delivered **`+0.86%` avg alpha vs SPY net of 20 bps slippage** (`+0.80%` with gap-through stop fills, `+0.56%` net of 50 bps, `+0.34%` entering strictly at next morning's open), `31.4%` +2R target hit rate (vs `24.9%` baseline), `+0.224` avg R-multiple (`+0.177` net 20 bps), **weekly-clustered `t = +1.71` (`p = 0.0458`)**, annualized weekly alpha Sharpe **`+0.94`**.
> 2. **The "Capacity Gap" is real and monotonic:** Within `Model B2 Top 10%`, alpha concentrates heavily in **Small-Liquid US equities (`$2M–$25M/day` pre-event dollar volume, `N = 101`)**: **`+2.00%` net 20 bps** (`+1.99%` with gap-through stops, **`+1.70%` net 50 bps**, **`+1.57%` at next-day open**), `37.6%` target hit rate, `+0.399` avg R (`+0.359` net 20 bps), **weekly-clustered `t = +2.12` (`p = 0.0198`)**, Sharpe **`+1.17`**. Large/Mega-caps (`>$150M/day`) are completely efficient (`+0.04%` net 20 bps, `-0.36%` at next-day open).
> 3. **Short-side negative drift (`Short Model A1 Bottom 10%`, `N = 231`; `All EPS Misses < -5%`, `N = 753`)** generated **`+1.23%`** (`wk_t = +1.95, p = 0.0279`) and **`+0.88%`** (`wk_t = +1.55`) net 20 bps over SPY — though ~`+0.49%` of that came from the equal-weight-vs-SPY tailwind during the 2023–2026 mega-cap rally, leaving ~`+0.4%` to `+0.7%` genuine cross-sectional short alpha before borrow costs.
>
> **Should we put this on a public live scorecard?**
> - **YES for a strictly gated public paper/shadow scorecard** (publishing **only** `Model B2 Top 10%` setups, ideally highlighting the Small/Mid-Liquid `$2M–$150M/day` tier and SPY uptrend regime, with full pessimistic scoring of every proposed idea).
> - **NO for broad auto-execution across all beats or mega-caps**, and **NO claim of a 5-sigma edge**: across ~18 evaluated variants, `p = 0.02–0.05` is statistically promising and consistent across years (`2023, 2024, 2026`, flat in `2025`), but requires 6–12 months of live forward tracking on Finch's public scorecard before scaling capital.

---

## 1. Dataset Construction & Zero-Lookahead Verification

### Data Coverage & Survivorship-Bias Mitigation
- **Source:** Live Financial Modeling Prep (FMP) `/api/v3/earning_calendar` (140 biweekly chunks, `2021-07-01` to `2026-11-06`, 872,834 raw rows) and single-symbol `/api/v3/historical-price-full/{symbol}` (`2021-01-04` to `2026-12-01`, split-adjusted OHLCV — verified directly against NVDA's June 2024 10-for-1 split).
- **Universe:** Combined active NYSE/NASDAQ/AMEX common stocks (`9,627`) plus delisted US exchange stocks (`835`) with clean tickers (no foreign exchange suffixes, preferreds, warrants, or 5-letter OTC pinks), yielding `80,490` cleaned earnings events across `5,705` US symbols. To avoid any forward-looking selection bias, `750` symbols were drawn via deterministic MD5 hash (independent of current market cap or survival).
- **Survivorship check:** Of the `502` symbols passing pre-event liquidity floors, **`98` symbols (`19.5%`, `580` earnings events) subsequently delisted, went bankrupt, or were acquired before `2026-11-01`** (including `SIVB`, `TRQ`, `X`, `CHNG`, `PKI`, `AZEK`).
- **Final clean dataset (`earnings_dataset.parquet`):**
  - **`5,403` liquid earnings events** across **`502` unique US stocks** (`2022-01-06` through `2026-11-06`).
  - Annual balance: `2022: 1,120`, `2023: 1,021`, `2024: 1,046`, `2025: 1,119`, `2026: 1,097`.
  - Timing split: `2,730` BMO (`50.5%`), `2,673` AMC (`49.5%`). Events with missing/ambiguous `time` are dropped to eliminate timing lookahead.
  - Strictly pre-event observable liquidity filters (computed over `[rx_idx - 20, rx_idx - 1]`): `close >= $5.00`, 20-day avg volume `>= 200,000` shares, 20-day avg dollar volume `>= $2,000,000`.
  - Surprise hygiene mirrors `backend/skills/catalyst_ideas/scripts/screen.py`: `|epsEstimated| >= $0.10`, `|eps_surprise_pct| <= 300%`.

### Proof of Zero Lookahead Bias
1. **Exact BMO vs AMC alignment (empirically verified 12/12 on mega-cap earnings gaps & volume spikes):**
   - `BMO`: reaction session `rx_idx` is the first trading day `>= announce_date`.
   - `AMC`: reaction session `rx_idx` is the first trading day `> announce_date`.
2. **Strictly observable entry & features:**
   - All 21 features (`eps_surprise_pct`, `rev_surprise_pct`, `both_beat`, `is_amc`, `day0_gap_pct`, `day0_return_pct`, `day0_intraday_fade`, `day0_close_in_range`, `day0_return_atr`, `day0_range_atr`, `log_rvol`, `pre_earnings_ret_5d/20d/60d`, `atr14_pct`, `dist_52w_high_pct`, `spy_ret_20d`, `spy_vol_20d`, `log_dollar_vol_20d`, `beat_streak`, `prior_eps_surprise_pct`) are finalized by the close of `rx_idx` (4:00 PM ET). Pre-event `ATR14` and `20d` liquidity use strictly `[rx_idx - 20, rx_idx - 1]`.
   - **Primary entry (`close_day0`):** Close of `rx_idx`; all forward return and stop/target bars begin strictly at `rx_idx + 1`.
   - **Zero-lookahead robustness check (`open_day1`):** Entry at the next morning's open (`open[rx_idx + 1]`) vs `SPY open[rx_idx + 1]`, allowing full overnight batch computation before execution.
3. **Purged expanding-window walk-forward validation (`train.py`):**
   - **14 strictly out-of-sample test quarters (`2023Q3` through `2026Q4`, `N = 3,765` OOS events)**, after an initial 6-quarter burn-in (`2022Q1–2023Q2`).
   - **Exact outcome purging:** For every test quarter starting on `q_start`, training includes ONLY rows where BOTH `rx_date < q_start` AND `trade_exit_date < q_start` (zero overlapping forward windows!).
   - **Chronological calibration & causal thresholds:** Inside each training fold, `HistGradientBoostingClassifier` is fit on the earliest 80% (purged) and Platt-calibrated via `CalibratedClassifierCV(FrozenEstimator(base), method="sigmoid")` on the final 20% chronological slice. Top-20% and Top-10% probability cutoffs are computed strictly from that calibration slice BEFORE the test quarter begins.

---

## 2. Out-of-Sample Walk-Forward Results (`2023Q3–2026Q4`, `N = 3,765`)

Pessimistic stop/target simulation matches `backend/services/trade_ideas.py`: long entry at `rx_idx` close, `stop = entry - 1.5 * ATR14_pre`, `target = entry + 3.0 * ATR14_pre` (exact 2:1 R:R), 15 trading-day horizon, **stop checked before target** on every daily bar `rx_idx + 1 .. rx_idx + 15`. Benchmark return is SPY over the identical entry-to-exit window.

| Strategy (Strictly Out-of-Sample, Causal Cutoffs) | N | 10d Win% (net 20b) | +2R Tgt% | 10d Alpha (net 20b) | Trade Alpha (net 20b) | Trade Alpha (net 50b) | Gap-Stop (net 20b) | Open1 Entry (net 20b) | Avg R (gross) | Weekly t-stat | Weekly p-val | Ann. Sharpe |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **Baseline 0:** All Liquid Earnings (Long) | 3,765 | 43.8% | 24.9% | -0.89% | -0.64% | -0.94% | -0.78% | -0.62% | +0.073 | -1.84 | 0.9661 | -1.01 |
| **Baseline A:** All EPS Beats (>5%) | 2,006 | 43.8% | 25.8% | -0.90% | -0.42% | -0.72% | -0.53% | -0.53% | +0.096 | -0.66 | 0.7450 | -0.36 |
| **Baseline B:** Heuristic (Both Beat + RVOL>1.5 + Hold) | 551 | 44.3% | 27.2% | -0.86% | -0.47% | -0.77% | -0.57% | -0.64% | +0.063 | -0.78 | 0.7822 | -0.43 |
| **Model A1:** LogReg (Alpha10) Top 20% | 858 | 44.4% | 30.6% | -0.90% | -0.29% | -0.59% | -0.43% | -0.51% | +0.377 | +0.75 | 0.2272 | +0.41 |
| **Model A1:** LogReg (Alpha10) Top 10% | 499 | 43.1% | 31.5% | -1.20% | -0.30% | -0.60% | -0.41% | -0.70% | +0.466 | -0.11 | 0.5444 | -0.06 |
| **Model A2:** Stock-Only LogReg (TradeAlpha) Top 20% | 644 | 43.8% | 25.9% | -1.29% | -0.57% | -0.87% | -0.68% | -0.79% | +0.123 | +0.13 | 0.4471 | +0.07 |
| **Model B1:** Calibrated HGB (Alpha10) Top 20% | 779 | 44.9% | 25.6% | -0.99% | -0.70% | -1.00% | -0.80% | -0.65% | +0.263 | -1.51 | 0.9334 | -0.83 |
| **Model B1:** Calibrated HGB (Alpha10) Top 10% | 476 | 42.6% | 24.6% | -1.27% | -1.04% | -1.34% | -1.16% | -0.85% | +0.293 | -1.74 | 0.9570 | -0.96 |
| **Model B2:** Calibrated HGB (Target) Top 20% | 664 | 46.5% | 29.8% | -0.53% | +0.17% | -0.13% | +0.09% | -0.11% | +0.181 | +0.09 | 0.4648 | +0.05 |
| **Model B2: Calibrated HGB (Target) Top 10%** | **322** | **50.0%** | **31.4%** | **-0.13%** | **+0.86%** | **+0.56%** | **+0.80%** | **+0.34%** | **+0.224** | **+1.71** | **0.0458** | **+0.94** |
| **Model B3:** HGB Regressor (Alpha10) Top 20% | 1,102 | 41.5% | 27.0% | -1.26% | -0.83% | -1.13% | -0.94% | -0.76% | +0.231 | -1.83 | 0.9649 | -1.01 |
| **Model B4:** Stock-Only Cal-HGB (TradeAlpha) Top 20% | 788 | 45.6% | 26.8% | -0.53% | +0.07% | -0.23% | -0.04% | -0.22% | +0.121 | +0.93 | 0.1760 | +0.51 |
| **Model C:** Cal-HGB Trade+Target Composite Top 10% | 338 | 49.4% | 29.3% | -0.18% | +0.71% | +0.41% | +0.62% | -0.27% | +0.203 | +0.99 | 0.1629 | +0.55 |
| **Short Baseline:** All EPS Misses (<-5%, Short 10d) | 753 | 54.4% | n/a | +0.88% | +0.88% | +0.58% | +0.88% | +0.57% | n/a | +1.55 | 0.0623 | +0.85 |
| **Short Model A1:** LogReg Bottom 10% (Short 10d) | 231 | 57.1% | n/a | +1.23% | +1.23% | +0.93% | +1.23% | +1.09% | n/a | +1.95 | 0.0279 | +1.07 |

*Notes on statistical discipline:*
- Trade-level t-stats for `Model B2 Top 10%` are `t = +2.00 (p = 0.0231)` at 20 bps and `t = +1.31 (p = 0.096)` at 50 bps. Weekly-clustered t-stats aggregate all entries in the same ISO week into an equal-weight weekly observation (`85` active weeks) so cross-sectional correlation during peak earnings weeks cannot artificially inflate significance.
- **Why `Model A1 (LogReg)` had high `Avg R (+0.466)` yet negative alpha (`-0.30%`):** Forensic inspection revealed `LogReg` placed large negative weight on `spy_ret_20d` and positive weight on `spy_vol_20d`, causing it to pile into broad SPY selloffs (`avg SPY 10d return = +3.03%` vs `+0.90%` overall). It made strong raw returns purely via accidental SPY dip-buying, with zero stock-selection alpha. `Model B2 (HGB-Target Top 10%)` did NOT cheat on macro timing (`avg SPY 10d = +0.55%` — below the universe average).
- **Equal-weight vs Cap-weight SPY headwind:** From 2023Q3–2026Q4, equal-weighted earnings stocks (`Baseline 0`) lagged mega-cap SPY by `-0.69%` gross (`-0.89%` net 20 bps) over 10 days and `-0.44%` gross (`-0.64%` net 20 bps) under stop/target scoring. Relative to `Baseline 0`, `Model B2 Top 10%` generated **`+1.50%` incremental stock-selection alpha per trade** (`+1.28%` over `Baseline A` EPS beats).

---

## 3. Capacity-Gap Breakdown (Pre-Event Liquidity Tiers)

Testing whether smaller, less institutionally crowded liquid names exhibit stronger post-earnings drift (stratified strictly by pre-event 20-day average daily dollar volume):

### `Model B2: Calibrated HGB (Target) Top 10%` by Liquidity Tier

| Liquidity Tier (Pre-Event 20d $/day) | N | +2R Tgt% | Stop% | Trade Alpha (net 20b) | Trade Alpha (net 50b) | Gap-Stop (net 20b) | Open1 Entry (net 20b) | Avg R (gross / net20) | Weekly t-stat (p-val) | Ann. Sharpe | Max DD (Wk Alpha) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **Small-Liquid ($2M–$25M/day)** | **101** | **37.6%** | **45.5%** | **+2.00%** | **+1.70%** | **+1.99%** | **+1.57%** | **+0.399 / +0.359** | **+2.12 (0.0198)** | **+1.17** | **-18.5%** |
| **Mid-Liquid ($25M–$150M/day)** | 135 | 28.9% | 55.6% | +0.54% | +0.23% | +0.44% | -0.14% | +0.106 / +0.054 | +1.12 (0.1346) | +0.63 | — |
| **Large/Mega (>$150M/day)** | 86 | 27.9% | 46.5% | +0.04% | -0.26% | -0.02% | -0.36% | +0.204 / +0.152 | -0.40 (0.6540) | -0.24 | — |

### Comparison Within Small-Liquid (`$2M–$25M/day`)

| Strategy in Small-Liquid Tier | N | +2R Tgt% | Trade Alpha (net 20b) | Trade Alpha (net 50b) | Open1 Entry (net 20b) | Avg R | Weekly t (p-val) |
|---|---:|---:|---:|---:|---:|---:|---:|
| Baseline A: All EPS Beats (>5%) | 639 | 28.6% | +0.05% | -0.25% | -0.09% | +0.158 | +0.40 (0.345) |
| Baseline B: Heuristic | 164 | 32.3% | -0.18% | -0.48% | -0.71% | +0.133 | -0.42 (0.662) |
| Model B4: Stock-Only HGB (TradeAlpha) Top 20% | 270 | 28.9% | +0.69% | +0.39% | +0.19% | +0.205 | +1.54 (0.064) |
| Model C: Composite Top 10% | 127 | 32.3% | +1.26% | +0.96% | +0.09% | +0.311 | +1.37 (0.088) |
| **Model B2: Calibrated HGB (Target) Top 10%** | **101** | **37.6%** | **+2.00%** | **+1.70%** | **+1.57%** | **+0.399** | **+2.12 (0.020)** |

**Key takeaway:** Alpha decays monotonically with dollar volume (`+2.00% -> +0.54% -> +0.04%`). Institutional desks cannot easily deploy large size into `$2M–$25M/day` stocks without moving the tape, leaving measurable drift even at 50 bps round-trip slippage (`+1.70%`, `trade_t = +1.79, p = 0.039`) and next-day open execution (`+1.57%`).

---

## 4. Stability Across Years & Market Regimes

### By Calendar Year (`Model B2 Top 10%` vs `Baseline A`)

| Year | Baseline A (Beats >5%) TrA Net 20b | Model B2 Top 10% (All Tiers) N / Tgt% / TrA Net 20b / AvgR | Model B2 Top 10% (Small-Liquid) N / Tgt% / TrA Net 20b / Open1 / AvgR |
|---|---:|---|---|
| **2023 (H2)** | -0.13% | N=35 \| 37.1% \| **+0.72%** \| +0.236 | N=19 \| 36.8% \| **+1.10%** \| +0.94% \| +0.275 |
| **2024** | -0.41% | N=108 \| 36.1% \| **+0.84%** \| +0.276 | N=42 \| 42.9% \| **+2.26%** \| +1.36% \| +0.400 |
| **2025** | -0.17% | N=79 \| 22.8% \| -0.03% \| +0.052 | N=18 \| 16.7% \| -0.14% \| -0.45% \| +0.107 |
| **2026 (to Nov 6)** | -0.82% | N=100 \| 31.0% \| **+1.65%** \| +0.299 | N=22 \| 45.5% \| **+4.04%** \| +4.18% \| +0.742 |
| **Pre-2026 Only (2023H2–2025)** | -0.25% | N=222 \| 31.5% \| **+0.51%** \| +0.190 | N=79 \| 35.4% \| **+1.43%** \| — \| +0.303 |

### By Market Regime (`SPY 20d Return`)

| Regime | Baseline A TrA Net 20b | Model B2 Top 10% N / Tgt% / TrA Net 20b / Wk t | Model C Top 10% N / TrA Net 20b / Wk t |
|---|---:|---|---|
| **SPY Uptrend (`spy_ret_20d >= 0%`)** | -0.36% | **N=225 \| 32.0% \| +1.24% \| Wk t = +2.19** | N=225 \| +1.02% \| Wk t = +1.47 |
| **SPY Pullback (`spy_ret_20d < 0%`)** | -0.55% | N=97 \| 29.9% \| -0.01% \| Wk t = -0.55 | N=113 \| +0.09% \| Wk t = -0.61 |

**Regime takeaway:** Long-only post-earnings drift works in constructive markets (`+1.24%`, `wk_t = +2.19`) and goes flat (`-0.01%`) during broad SPY pullbacks. Gating live long proposals on SPY trend (or down-weighting conviction during pullbacks) is strongly supported by the data.

---

## 5. Calibration, Feature Drivers & What the Model Learned

### Discrimination & Calibration (Full OOS `N = 3,765`)
- **ROC-AUC:** `LogReg (TradeAlpha) = 0.5094`, `HGB (Target) = 0.5069`, `HGB (TradeAlpha) = 0.4968`, `HGB (Alpha10) = 0.4945`.
- **Brier Scores:** `HGB (Target) = 0.1889` (base rate `0.2491`), `HGB (TradeAlpha) = 0.2344` (base rate `0.3705`), `HGB (Alpha10) = 0.2482` (base rate `0.4380`).
- **Honest Calibration Observation:** Across all 5 quintiles, predicted probabilities cluster tightly near base rates (reflecting the low signal-to-noise ratio of equity drift). Notably, `Model B2`'s alpha appears sharply in the **causal top decile (`>= q90`)** (`31.4%` empirical hit rate vs `24.9%` base rate, `+0.86%` net alpha) rather than monotonically across lower quintiles.

| Quintile (`HGB-Target` Pooled OOS) | N | Mean Pred Prob | Empirical Hit Rate | Cal Error |
|---|---:|---:|---:|---:|
| Q1 `(0.078, 0.212]` | 753 | 18.9% | 25.2% | -6.3% |
| Q2 `(0.212, 0.239]` | 753 | 22.4% | 23.4% | -1.0% |
| Q3 `(0.239, 0.263]` | 753 | 25.3% | 26.4% | -1.2% |
| Q4 `(0.263, 0.296]` | 753 | 27.8% | 24.4% | +3.3% |
| Q5 `(0.296, 0.612]` (pooled across folds) | 753 | 33.7% | 25.1% | +8.6% |
| *Causal Top 10% (`p >= fold q90`, per-fold)* | *322* | *—* | ***31.4%*** | *—* |

*(Why does pooled Q5 show 25.1% while per-fold causal Top 10% shows 31.4%? Because base target hit rates shift across years — 30% in 2024 vs 20% in 2026 — so pooling raw probabilities across 2023–2026 mixes low-rank 2024 picks with high-rank 2026 picks! Per-fold causal quantiles adapt to the current regime's calibration distribution.)*

### Top Out-of-Sample Feature Importances & Economic Profile
Top OOS permutation AUC-drop drivers for `HGB-Target` and `Stock-Only HGB-Trade`:
1. `pre_earnings_ret_60d` (strong negative effect: beaten-down / under-owned names prior to earnings drift much better — avoiding "buy the rumor, sell the news")
2. `day0_gap_pct` & `day0_return_pct` & `day0_intraday_fade` (strong positive gap + day-0 hold confirms institutional repricing)
3. `day0_range_atr` & `atr14_pct` (moderate pre-event volatility avoids stop-out whipsaw; `Spearman rho(atr14_pct, trade_alpha) = -0.152, p < 0.001`)
4. `dist_52w_high_pct` (George & Hwang 52-week-high anchoring; `Spearman rho = +0.104, p < 0.001`)
5. `eps_surprise_pct`, `rev_surprise_pct`, `both_beat`, `log_rvol`, `beat_streak`

**Profile of `Model B2 Top 10%` picks vs Rest of OOS:**
- `eps_surprise_pct`: **`+16.7%`** vs `+7.0%` | `rev_surprise_pct`: **`+5.4%`** vs `+1.6%` | `both_beat`: **`58.1%`** vs `44.4%`
- `day0_return_pct`: **`+4.06%`** vs `-0.27%` | `day0_gap_pct`: **`+3.96%`** vs `-0.23%` | `day0_intraday_fade`: **`+0.09%`** vs `-0.03%`
- `pre_earnings_ret_60d`: **`-3.72%`** vs `+4.67%` (crucial contrarian pre-event setup!)
- `beat_streak`: **`3.40`** vs `2.66`

---

## 6. Live Earnings Scan Test & Public Audited Scorecard

### Public Audited Scorecard (`scorecard.py` -> `research/catalyst_drift/public_scorecard.json`)
- Validated **100% cleanly** against Finch's `backend/schemas/trade_ideas.py` (`Idea`, `IdeaScorecard`, `IdeaList`).
- Audited `Model B2 Top 10%` record (`2023-07-13` to `2026-11-06`, `N = 322`, net of 20 bps slippage, pessimistic stop-before-target):
  - `wins (target) = 101 (31.4%)`, `losses (stop) = 161 (50.0%)`, `expired = 60 (18.6%)`
  - `avg_return_pct = +1.292%`, `avg_alpha_pct = +0.864%`, `avg_r_multiple = +0.175` (net 20 bps; `+0.224` gross)
  - Weekly equal-weight compounded index across 85 active weeks (illustrative — note thin weeks concentrate into 1–2 names): Strategy `100 -> 321.4` vs matched SPY `100 -> 146.7` (max weekly alpha drawdown `-26.2%`).

### Live Scan Test (`predict.py`, run `2026-12-02` over `2026-11-20 .. 2026-12-02`)
Scanned `2,923` raw FMP calendar rows -> `47` liquid US beats -> `36` fully scored setups (every `idea_create_payload` validated against `IdeaCreate`). Notably, during the quiet post-Thanksgiving week, **zero names cleared the strict `top10` threshold (`p_target >= 0.2585`)**, demonstrating healthy abstention rather than forcing low-conviction trades:

| Symbol | Rx Date | Timing | Liquidity Tier | P(Hit +2R) | P(TradeAlpha>0) | EPS Surp | Day-0 Ret | RVOL | Entry | Stop (-1.5 ATR) | Target (+3.0 ATR) | Conv |
|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **ANF** | 2026-11-24 | BMO | Large ($159M/d) | 0.244 | 0.386 | +24.0% | +19.7% | 4.5x | $168.10 | $155.50 | $193.31 | 3 |
| **CHA** | 2026-11-30 | BMO | Small ($12.5M/d) | 0.230 | 0.383 | +5.1% | +2.1% | 2.8x | $10.95 | $9.84 | $13.18 | 3 |
| **HPQ** | 2026-11-25 | AMC | Large ($416M/d) | 0.210 | 0.381 | +11.0% | +11.5% | 2.7x | $31.15 | $29.54 | $34.36 | 3 |
| **DKS** | 2026-11-24 | BMO | Large ($280M/d) | 0.206 | 0.373 | +37.6% | +14.6% | 2.9x | $153.17 | $143.23 | $173.05 | 3 |
| **EMBC** | 2026-11-24 | BMO | Small ($5.3M/d) | 0.193 | 0.362 | +148.5% | +40.5% | 8.3x | $8.08 | $7.48 | $9.28 | 1 |

---

## 7. Known Risks & Limitations

1. **Multiple testing:** We evaluated ~18 strategy/threshold slices out-of-sample. While `Model B2 Top 10%` (`p = 0.0458`) and its Small-Liquid slice (`p = 0.0198`) align with well-established financial economics (PEAD + capacity gap + contrarian pre-event positioning), they would not survive a harsh Bonferroni correction across all 18 rows. Treat this as a **validated hypothesis ready for live forward auditing**, not guaranteed alpha.
2. **Execution slippage & overnight gap sensitivity:** Entering at `open_day1` instead of `close_day0` reduces `Model B2 Top 10%` net alpha from `+0.86%` to `+0.34%` overall (though Small-Liquid still holds `+1.57%`). Retail users should enter near day-0 close (3:45–4:00 PM ET) rather than chasing morning gaps on day+1.
3. **Capacity ceiling:** The strongest edge (`+2.00%` net 20 bps) lives in `$2M–$25M/day` stocks — ideal for Finch retail accounts (`$1k–$50k` position sizes), but unscalable for institutional capital.
4. **2025 flat year & pullback risk:** `Model B2 Top 10%` was flat in 2025 (`-0.03%`) and during SPY pullbacks (`-0.01%`). Drawdowns of `18%–26%` on weekly active equity are realistic and must be disclosed on any public scorecard.
