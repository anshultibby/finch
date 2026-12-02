"""Configuration constants for the Catalyst / Post-Earnings Drift engine."""
from __future__ import annotations

from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
BACKEND_DIR = PACKAGE_DIR.parent.parent
PROJECT_ROOT = BACKEND_DIR.parent

ARTIFACT_DIR = PACKAGE_DIR / "artifacts"
MODEL_ARTIFACT_PATH = ARTIFACT_DIR / "catalyst_drift_model.joblib"

RESEARCH_DIR = PROJECT_ROOT / "research" / "catalyst_drift"
CACHE_DIR = RESEARCH_DIR / "cache"
CALENDAR_CACHE_DIR = CACHE_DIR / "earnings_calendar"
PRICES_CACHE_DIR = CACHE_DIR / "prices_5y"
DATASET_PATH = RESEARCH_DIR / "earnings_dataset.parquet"
OOS_PREDICTIONS_PATH = RESEARCH_DIR / "oos_predictions.parquet"
BACKTEST_SUMMARY_PATH = RESEARCH_DIR / "backtest_summary.json"
SCORECARD_JSON_PATH = RESEARCH_DIR / "public_scorecard.json"

# Historical date coverage
# Fetch calendar starting 2021-07-01 so Q1 2022 events have valid prior beat_streak.
CALENDAR_START_DATE = "2021-07-01"
EVENTS_START_DATE = "2022-01-01"
# Leave >= 15 full trading days before latest market bar (2026-12-01) so every
# event has complete forward outcomes without right-censoring.
EVENTS_END_DATE = "2026-11-06"
PRICE_START_DATE = "2021-01-01"
PRICE_END_DATE = "2026-12-02"

# Strict pre-event liquidity floors (observable strictly BEFORE earnings reaction)
MIN_PRE_PRICE = 5.0
MIN_PRE_AVG_VOL_20D = 200_000
MIN_PRE_DOLLAR_VOL_20D = 2_000_000.0  # $2M daily dollar volume

# Surprise hygiene (mirrors skills/catalyst_ideas/scripts/screen.py)
MIN_ABS_EPS_ESTIMATE = 0.10
MAX_ABS_EPS_SURPRISE_PCT = 300.0
MIN_ABS_REV_ESTIMATE = 1_000_000.0
MAX_ABS_REV_SURPRISE_PCT = 200.0

# Pessimistic trade simulation parameters (matching services/trade_ideas.py)
STOP_ATR_MULT = 1.5
TARGET_ATR_MULT = 3.0  # 2:1 reward:risk
TRADE_HORIZON_DAYS = 15
DEFAULT_SLIPPAGE_BPS = 20.0  # 0.20% round-trip
STRESS_SLIPPAGE_BPS = 50.0   # 0.50% round-trip

# Strictly observable features at day-0 close (zero lookahead)
FEATURE_COLUMNS = [
    "eps_surprise_pct",
    "rev_surprise_pct",
    "both_beat",
    "is_amc",
    "day0_gap_pct",
    "day0_return_pct",
    "day0_intraday_fade",
    "day0_close_in_range",
    "day0_return_atr",
    "day0_range_atr",
    "log_rvol",
    "pre_earnings_ret_5d",
    "pre_earnings_ret_20d",
    "pre_earnings_ret_60d",
    "atr14_pct",
    "dist_52w_high_pct",
    "spy_ret_20d",
    "spy_vol_20d",
    "log_dollar_vol_20d",
    "beat_streak",
    "prior_eps_surprise_pct",
]

# Strictly stock-specific catalyst features (excludes SPY macro features to prevent
# accidental market-timing / regime overfitting on SPY bounces)
STOCK_ONLY_FEATURES = [
    c for c in FEATURE_COLUMNS if c not in ("spy_ret_20d", "spy_vol_20d")
]

US_EXCHANGES = {"NYSE", "NASDAQ", "AMEX"}
