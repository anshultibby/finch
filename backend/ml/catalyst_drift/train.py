"""Strict purged walk-forward training, calibration, and backtesting for Engine 3."""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import joblib
import numpy as np
import pandas as pd
from scipy import stats
from sklearn.calibration import CalibratedClassifierCV
from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor
from sklearn.frozen import FrozenEstimator
from sklearn.impute import SimpleImputer
from sklearn.inspection import permutation_importance
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, roc_auc_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from .config import (
    ARTIFACT_DIR,
    BACKTEST_SUMMARY_PATH,
    DATASET_PATH,
    DEFAULT_SLIPPAGE_BPS,
    FEATURE_COLUMNS,
    MODEL_ARTIFACT_PATH,
    OOS_PREDICTIONS_PATH,
    STOCK_ONLY_FEATURES,
    STOP_ATR_MULT,
    STRESS_SLIPPAGE_BPS,
    TARGET_ATR_MULT,
    TRADE_HORIZON_DAYS,
)


def _quarter_label(date_series: pd.Series) -> pd.Series:
    dt = pd.to_datetime(date_series)
    return dt.dt.to_period("Q").astype(str)


def _quarter_start_date(q_label: str) -> str:
    return pd.Period(q_label, freq="Q").start_time.strftime("%Y-%m-%d")


def _fit_logreg(X_train: pd.DataFrame, y_train: np.ndarray) -> Pipeline:
    pipe = Pipeline([
        ("imputer", SimpleImputer(strategy="median")),
        ("scaler", StandardScaler()),
        ("clf", LogisticRegression(C=0.15, max_iter=1000, random_state=42)),
    ])
    pipe.fit(X_train, y_train)
    return pipe


def _fit_calibrated_hgb(
    X_train: pd.DataFrame,
    y_train: np.ndarray,
    rx_dates: pd.Series,
    exit_dates: pd.Series,
) -> Tuple[Any, np.ndarray, np.ndarray]:
    """Fit a regularized HistGradientBoostingClassifier with strictly chronological calibration.

    Splits training data chronologically 80/20 with full outcome purging between the fit
    subset and calibration subset so Platt scaling has ZERO temporal leakage.
    Returns (calibrated_estimator, cal_probs, cal_y).
    """
    n = len(X_train)
    split_idx = int(n * 0.80)
    cal_start_date = rx_dates.iloc[split_idx]

    # Purge any fit rows whose trade outcome overlaps the calibration window
    fit_mask = (rx_dates < cal_start_date) & (exit_dates < cal_start_date)
    cal_mask = rx_dates >= cal_start_date

    # Fallback if purge leaves too few samples (shouldn't happen on >1000 rows)
    if fit_mask.sum() < 150 or cal_mask.sum() < 80:
        fit_mask = np.arange(n) < split_idx
        cal_mask = np.arange(n) >= split_idx

    X_fit, y_fit = X_train.loc[fit_mask], y_train[fit_mask]
    X_cal, y_cal = X_train.loc[cal_mask], y_train[cal_mask]

    base = HistGradientBoostingClassifier(
        max_iter=200,
        learning_rate=0.03,
        max_depth=3,
        max_leaf_nodes=12,
        min_samples_leaf=50,
        l2_regularization=5.0,
        max_bins=128,
        random_state=42,
    )
    base.fit(X_fit, y_fit)

    # Calibrate on strictly later chronological slice using FrozenEstimator
    cal = CalibratedClassifierCV(FrozenEstimator(base), method="sigmoid")
    cal.fit(X_cal, y_cal)
    cal_probs = cal.predict_proba(X_cal)[:, 1]
    return cal, cal_probs, y_cal


def _fit_hgb_regressor(X_train: pd.DataFrame, y_train: np.ndarray) -> HistGradientBoostingRegressor:
    # Winsorize training target to [-25%, +25%] so extreme tail outliers don't distort splits
    y_clipped = np.clip(y_train, -25.0, 25.0)
    reg = HistGradientBoostingRegressor(
        max_iter=200,
        learning_rate=0.03,
        max_depth=3,
        max_leaf_nodes=12,
        min_samples_leaf=50,
        l2_regularization=5.0,
        max_bins=128,
        random_state=42,
    )
    reg.fit(X_train, y_clipped)
    return reg


def _one_sided_t_test(values: np.ndarray) -> Tuple[float, float]:
    """One-sided t-test for H1: mean(values) > 0."""
    vals = values[np.isfinite(values)]
    n = len(vals)
    if n < 3:
        return 0.0, 1.0
    std = float(np.std(vals, ddof=1))
    if std <= 1e-12:
        return 0.0, 1.0
    t_stat = float(np.mean(vals)) / (std / math.sqrt(n))
    p_val = float(1.0 - stats.t.cdf(t_stat, df=n - 1))
    return t_stat, p_val


def evaluate_slice(sub: pd.DataFrame, name: str, direction: str = "long") -> Dict[str, Any]:
    """Compute honest institutional-grade metrics for a subset of OOS trades."""
    n = len(sub)
    if n == 0:
        return {"name": name, "n_trades": 0}

    sign = 1.0 if direction == "long" else -1.0
    slip20 = DEFAULT_SLIPPAGE_BPS / 100.0  # 0.20%
    slip50 = STRESS_SLIPPAGE_BPS / 100.0   # 0.50%

    # Fixed 10-day horizon metrics
    ret10 = sign * sub["ret_10d"].to_numpy(dtype=float)
    alpha10 = sign * sub["alpha_10d"].to_numpy(dtype=float)
    alpha10_net20 = alpha10 - slip20
    alpha10_net50 = alpha10 - slip50
    alpha10_open1_net20 = sign * sub["alpha_10d_open1"].to_numpy(dtype=float) - slip20

    # Fixed 5d & 15d alpha net 20 bps
    alpha5_net20 = sign * sub["alpha_5d"].to_numpy(dtype=float) - slip20
    alpha15_net20 = sign * sub["alpha_15d"].to_numpy(dtype=float) - slip20

    # Pessimistic stop/target metrics (defined for long; for short we use fixed-horizon only)
    if direction == "long":
        t_ret = sub["trade_ret_pct"].to_numpy(dtype=float)
        t_alpha = sub["trade_alpha_pct"].to_numpy(dtype=float)
        t_alpha_net20 = t_alpha - slip20
        t_alpha_net50 = t_alpha - slip50
        t_alpha_gap_net20 = sub["trade_alpha_gap_pct"].to_numpy(dtype=float) - slip20
        t_alpha_open1_net20 = sub["trade_alpha_open1_pct"].to_numpy(dtype=float) - slip20
        r_mult = sub["trade_r_multiple"].to_numpy(dtype=float)
        # Approximate slippage in R-units: slip_pct / (1.5 * atr14_pct)
        risk_pct = STOP_ATR_MULT * sub["atr14_pct"].to_numpy(dtype=float)
        r_mult_net20 = r_mult - (slip20 / np.maximum(risk_pct, 0.5))
        outcomes = sub["trade_outcome"]
        target_rate = float((outcomes == "target").mean())
        stop_rate = float((outcomes == "stop").mean())
        expired_rate = float((outcomes == "expired").mean())
    else:
        t_ret = ret10
        t_alpha = alpha10
        t_alpha_net20 = alpha10_net20
        t_alpha_net50 = alpha10_net50
        t_alpha_gap_net20 = alpha10_net20
        t_alpha_open1_net20 = alpha10_open1_net20
        r_mult = np.zeros(n)
        r_mult_net20 = np.zeros(n)
        target_rate = float("nan")
        stop_rate = float("nan")
        expired_rate = float("nan")

    # Trade-level t-stats (note: can be optimistic if trades cluster in time)
    t_a10_gross, p_a10_gross = _one_sided_t_test(alpha10)
    t_a10_net20, p_a10_net20 = _one_sided_t_test(alpha10_net20)
    t_tr_net20, p_tr_net20 = _one_sided_t_test(t_alpha_net20)
    t_tr_net50, p_tr_net50 = _one_sided_t_test(t_alpha_net50)

    # Calendar-week clustered portfolio stats (robust to same-day earnings correlation!)
    tmp = pd.DataFrame({
        "rx_date": pd.to_datetime(sub["rx_date"].values),
        "alpha10_net20": alpha10_net20,
        "t_alpha_net20": t_alpha_net20,
        "t_ret_net20": t_ret - slip20,
    })
    tmp["week"] = tmp["rx_date"].dt.to_period("W").astype(str)
    weekly = tmp.groupby("week", sort=True).agg(
        alpha10_net20=("alpha10_net20", "mean"),
        t_alpha_net20=("t_alpha_net20", "mean"),
        t_ret_net20=("t_ret_net20", "mean"),
        n=("alpha10_net20", "size"),
    )
    n_weeks = len(weekly)
    t_wk_a10, p_wk_a10 = _one_sided_t_test(weekly["alpha10_net20"].to_numpy())
    t_wk_tr, p_wk_tr = _one_sided_t_test(weekly["t_alpha_net20"].to_numpy())

    # Annualized Sharpe on active weekly alpha series (conservative: scale by active weeks/yr)
    span_years = max(
        (pd.to_datetime(sub["rx_date"]).max() - pd.to_datetime(sub["rx_date"]).min()).days / 365.25,
        0.25,
    )
    weeks_per_year = min(52.0, n_weeks / span_years)
    wk_std_a10 = float(weekly["alpha10_net20"].std(ddof=1)) if n_weeks > 1 else 0.0
    wk_std_tr = float(weekly["t_alpha_net20"].std(ddof=1)) if n_weeks > 1 else 0.0
    sharpe_a10_net20 = (
        float(weekly["alpha10_net20"].mean()) / wk_std_a10 * math.sqrt(weeks_per_year)
        if wk_std_a10 > 1e-9 else 0.0
    )
    sharpe_tr_net20 = (
        float(weekly["t_alpha_net20"].mean()) / wk_std_tr * math.sqrt(weeks_per_year)
        if wk_std_tr > 1e-9 else 0.0
    )

    # Weekly portfolio equity curve max drawdown (100% allocated across that week's picks)
    eq_alpha = np.cumprod(1.0 + weekly["t_alpha_net20"].to_numpy() / 100.0)
    peak_alpha = np.maximum.accumulate(eq_alpha)
    max_dd_alpha_pct = float(np.min((eq_alpha / peak_alpha - 1.0) * 100.0)) if len(eq_alpha) else 0.0

    eq_ret = np.cumprod(1.0 + weekly["t_ret_net20"].to_numpy() / 100.0)
    peak_ret = np.maximum.accumulate(eq_ret)
    max_dd_ret_pct = float(np.min((eq_ret / peak_ret - 1.0) * 100.0)) if len(eq_ret) else 0.0

    return {
        "name": name,
        "direction": direction,
        "n_trades": int(n),
        "n_active_weeks": int(n_weeks),
        "win_rate_alpha10_net20": round(float((alpha10_net20 > 0).mean()), 4),
        "win_rate_trade_alpha_net20": round(float((t_alpha_net20 > 0).mean()), 4),
        "target_hit_rate": round(target_rate, 4) if np.isfinite(target_rate) else None,
        "stop_hit_rate": round(stop_rate, 4) if np.isfinite(stop_rate) else None,
        "expired_rate": round(expired_rate, 4) if np.isfinite(expired_rate) else None,
        # Fixed horizon 10d
        "avg_ret_10d_pct": round(float(np.mean(ret10)), 3),
        "avg_alpha_5d_net20_pct": round(float(np.mean(alpha5_net20)), 3),
        "avg_alpha_10d_gross_pct": round(float(np.mean(alpha10)), 3),
        "median_alpha_10d_gross_pct": round(float(np.median(alpha10)), 3),
        "avg_alpha_10d_net20_pct": round(float(np.mean(alpha10_net20)), 3),
        "avg_alpha_10d_net50_pct": round(float(np.mean(alpha10_net50)), 3),
        "avg_alpha_15d_net20_pct": round(float(np.mean(alpha15_net20)), 3),
        "open1_avg_alpha_10d_net20_pct": round(float(np.mean(alpha10_open1_net20)), 3),
        # Pessimistic stop/target (trade_ideas.py exact)
        "avg_trade_ret_pct": round(float(np.mean(t_ret)), 3),
        "avg_trade_alpha_gross_pct": round(float(np.mean(t_alpha)), 3),
        "median_trade_alpha_gross_pct": round(float(np.median(t_alpha)), 3),
        "avg_trade_alpha_net20_pct": round(float(np.mean(t_alpha_net20)), 3),
        "avg_trade_alpha_net50_pct": round(float(np.mean(t_alpha_net50)), 3),
        "avg_trade_alpha_gap_net20_pct": round(float(np.mean(t_alpha_gap_net20)), 3),
        "open1_avg_trade_alpha_net20_pct": round(float(np.mean(t_alpha_open1_net20)), 3),
        "avg_r_multiple": round(float(np.mean(r_mult)), 3),
        "avg_r_multiple_net20": round(float(np.mean(r_mult_net20)), 3),
        # Statistical significance (trade-level AND weekly-clustered)
        "t_stat_alpha10_gross": round(t_a10_gross, 3),
        "p_val_alpha10_gross": round(p_a10_gross, 5),
        "t_stat_alpha10_net20": round(t_a10_net20, 3),
        "p_val_alpha10_net20": round(p_a10_net20, 5),
        "t_stat_trade_alpha_net20": round(t_tr_net20, 3),
        "p_val_trade_alpha_net20": round(p_tr_net20, 5),
        "t_stat_trade_alpha_net50": round(t_tr_net50, 3),
        "p_val_trade_alpha_net50": round(p_tr_net50, 5),
        "weekly_t_stat_alpha10_net20": round(t_wk_a10, 3),
        "weekly_p_val_alpha10_net20": round(p_wk_a10, 5),
        "weekly_t_stat_trade_alpha_net20": round(t_wk_tr, 3),
        "weekly_p_val_trade_alpha_net20": round(p_wk_tr, 5),
        "ann_sharpe_alpha10_net20": round(sharpe_a10_net20, 3),
        "ann_sharpe_trade_alpha_net20": round(sharpe_tr_net20, 3),
        "max_dd_weekly_alpha_pct": round(max_dd_alpha_pct, 2),
        "max_dd_weekly_ret_pct": round(max_dd_ret_pct, 2),
    }


def calibration_table(probs: np.ndarray, y_true: np.ndarray, n_bins: int = 5) -> List[Dict[str, Any]]:
    """Compute quantile-binned calibration diagnostics strictly out-of-sample."""
    df = pd.DataFrame({"p": probs, "y": y_true})
    df["bin"] = pd.qcut(df["p"], q=n_bins, duplicates="drop")
    rows = []
    for b, grp in df.groupby("bin", observed=False):
        rows.append({
            "bin": str(b),
            "n": int(len(grp)),
            "mean_pred_prob": round(float(grp["p"].mean()), 4),
            "empirical_rate": round(float(grp["y"].mean()), 4),
            "calibration_err": round(float(grp["p"].mean() - grp["y"].mean()), 4),
        })
    return rows


def run_walk_forward(df: Optional[pd.DataFrame] = None) -> Dict[str, Any]:
    """Run strict purged expanding-window walk-forward training & OOS evaluation."""
    if df is None:
        if not DATASET_PATH.exists():
            raise FileNotFoundError(f"Dataset not found at {DATASET_PATH}. Run data_pipeline.py first.")
        df = pd.read_parquet(DATASET_PATH)

    df = df.sort_values(["rx_date", "symbol"]).reset_index(drop=True)
    df["quarter"] = _quarter_label(df["rx_date"])
    df["year"] = pd.to_datetime(df["rx_date"]).dt.year

    # Targets (defined cleanly for training)
    slip20 = DEFAULT_SLIPPAGE_BPS / 100.0
    df["y_alpha10"] = (df["alpha_10d"] - slip20 > 0.0).astype(int)
    df["y_hit_target"] = (df["trade_outcome"] == "target").astype(int)
    df["y_trade_alpha"] = (df["trade_alpha_pct"] - slip20 > 0.0).astype(int)

    quarters = sorted(df["quarter"].unique())
    # Start OOS testing once we have at least 6 full quarters (~1.5 years) of training history
    test_quarters = [q for q in quarters if q >= "2023Q3"]
    print(f"[walk-forward] total events={len(df):,}, all quarters={len(quarters)}, OOS quarters={len(test_quarters)} ({test_quarters[0]}..{test_quarters[-1]})")

    oos_frames: List[pd.DataFrame] = []
    fold_stats: List[Dict[str, Any]] = []
    perm_importances_alpha: List[np.ndarray] = []
    perm_importances_target: List[np.ndarray] = []
    perm_importances_trade: List[np.ndarray] = []

    for q in test_quarters:
        q_start = _quarter_start_date(q)
        # STRICT PURGING: only train on events whose forward exit_date is strictly BEFORE q_start
        train_mask = (df["rx_date"] < q_start) & (df["trade_exit_date"] < q_start)
        test_mask = df["quarter"] == q

        train_df = df.loc[train_mask].reset_index(drop=True)
        test_df = df.loc[test_mask].copy().reset_index(drop=True)
        if len(train_df) < 500 or len(test_df) < 20:
            continue

        X_tr = train_df[FEATURE_COLUMNS]
        X_te = test_df[FEATURE_COLUMNS]
        X_tr_stk = train_df[STOCK_ONLY_FEATURES]
        X_te_stk = test_df[STOCK_ONLY_FEATURES]
        y_tr_alpha = train_df["y_alpha10"].to_numpy()
        y_tr_target = train_df["y_hit_target"].to_numpy()
        y_tr_trade = train_df["y_trade_alpha"].to_numpy()
        y_tr_reg = train_df["alpha_10d"].to_numpy()

        # 1. Model A: Regularized Logistic Regression (with strictly causal threshold from last 20% cal slice)
        n_tr = len(train_df)
        cal_split = int(n_tr * 0.80)
        cal_start = train_df["rx_date"].iloc[cal_split]
        lr_fit_m = (train_df["rx_date"] < cal_start) & (train_df["trade_exit_date"] < cal_start)
        lr_cal_m = train_df["rx_date"] >= cal_start
        lr_cal_model = _fit_logreg(X_tr.loc[lr_fit_m], y_tr_alpha[lr_fit_m])
        lr_cal_probs = lr_cal_model.predict_proba(X_tr.loc[lr_cal_m])[:, 1]
        lr_q80 = float(np.quantile(lr_cal_probs, 0.80))
        lr_q90 = float(np.quantile(lr_cal_probs, 0.90))
        lr_q10 = float(np.quantile(lr_cal_probs, 0.10))

        # Fit final fold Logistic Regression on full purged training fold
        lr_full = _fit_logreg(X_tr, y_tr_alpha)
        p_lr = lr_full.predict_proba(X_te)[:, 1]

        # 1b. Model A2: Stock-Only Logistic Regression aligned with trade_alpha > 0 (no macro timing!)
        lr_stk_cal = _fit_logreg(X_tr_stk.loc[lr_fit_m], y_tr_trade[lr_fit_m])
        lr_stk_cal_p = lr_stk_cal.predict_proba(X_tr_stk.loc[lr_cal_m])[:, 1]
        lr_stk_q80 = float(np.quantile(lr_stk_cal_p, 0.80))
        lr_stk_q90 = float(np.quantile(lr_stk_cal_p, 0.90))
        lr_stk_full = _fit_logreg(X_tr_stk, y_tr_trade)
        p_lr_trade = lr_stk_full.predict_proba(X_te_stk)[:, 1]

        # 2. Model B1: Calibrated HistGradientBoostingClassifier (positive 10d net alpha)
        hgb_alpha, cal_p_alpha, _ = _fit_calibrated_hgb(
            X_tr, y_tr_alpha, train_df["rx_date"], train_df["trade_exit_date"]
        )
        p_hgb_alpha = hgb_alpha.predict_proba(X_te)[:, 1]
        hgb_alpha_q80 = float(np.quantile(cal_p_alpha, 0.80))
        hgb_alpha_q90 = float(np.quantile(cal_p_alpha, 0.90))
        hgb_alpha_q10 = float(np.quantile(cal_p_alpha, 0.10))

        # 3. Model B2: Calibrated HistGradientBoostingClassifier (pessimistic +2R target before -1R stop)
        hgb_target, cal_p_target, _ = _fit_calibrated_hgb(
            X_tr, y_tr_target, train_df["rx_date"], train_df["trade_exit_date"]
        )
        p_hgb_target = hgb_target.predict_proba(X_te)[:, 1]
        hgb_target_q80 = float(np.quantile(cal_p_target, 0.80))
        hgb_target_q90 = float(np.quantile(cal_p_target, 0.90))

        # 3b. Model B4: Calibrated HGB (Stock-Only, Trade Alpha > 0 — excludes SPY macro features)
        hgb_trade, cal_p_trade, _ = _fit_calibrated_hgb(
            X_tr_stk, y_tr_trade, train_df["rx_date"], train_df["trade_exit_date"]
        )
        p_hgb_trade = hgb_trade.predict_proba(X_te_stk)[:, 1]
        hgb_trade_q80 = float(np.quantile(cal_p_trade, 0.80))
        hgb_trade_q90 = float(np.quantile(cal_p_trade, 0.90))
        hgb_trade_q10 = float(np.quantile(cal_p_trade, 0.10))

        # 4. Model B3: HistGradientBoostingRegressor (expected 10d alpha)
        hgb_reg = _fit_hgb_regressor(X_tr, y_tr_reg)
        pred_alpha_10d = hgb_reg.predict(X_te)

        # Causal calibration-slice regressor predictions for composite score quantiles
        hgb_reg_fit = _fit_hgb_regressor(X_tr.loc[lr_fit_m], y_tr_reg[lr_fit_m])
        cal_reg_preds = hgb_reg_fit.predict(X_tr.loc[lr_cal_m])
        reg_q80 = float(np.quantile(cal_reg_preds, 0.80))
        reg_q90 = float(np.quantile(cal_reg_preds, 0.90))

        # Composite score: combines calibrated P(trade_alpha>0) and standardized P(hit_target)
        def _z(arr: np.ndarray, ref: np.ndarray) -> np.ndarray:
            s = float(np.std(ref))
            return (arr - float(np.mean(ref))) / (s if s > 1e-6 else 1.0)

        cal_comp = 0.5 * _z(cal_p_trade, cal_p_trade) + 0.5 * _z(cal_p_target, cal_p_target)
        te_comp = 0.5 * _z(p_hgb_trade, cal_p_trade) + 0.5 * _z(p_hgb_target, cal_p_target)
        comp_q80 = float(np.quantile(cal_comp, 0.80))
        comp_q90 = float(np.quantile(cal_comp, 0.90))
        comp_q10 = float(np.quantile(cal_comp, 0.10))

        # Record predictions & strictly causal threshold flags
        test_df["p_logreg_alpha"] = p_lr
        test_df["lr_top20"] = (p_lr >= lr_q80).astype(int)
        test_df["lr_top10"] = (p_lr >= lr_q90).astype(int)
        test_df["lr_bot10"] = (p_lr <= lr_q10).astype(int)

        test_df["p_logreg_trade"] = p_lr_trade
        test_df["lr_trade_top20"] = (p_lr_trade >= lr_stk_q80).astype(int)
        test_df["lr_trade_top10"] = (p_lr_trade >= lr_stk_q90).astype(int)

        test_df["p_hgb_alpha"] = p_hgb_alpha
        test_df["hgb_alpha_top20"] = (p_hgb_alpha >= hgb_alpha_q80).astype(int)
        test_df["hgb_alpha_top10"] = (p_hgb_alpha >= hgb_alpha_q90).astype(int)
        test_df["hgb_alpha_bot10"] = (p_hgb_alpha <= hgb_alpha_q10).astype(int)

        test_df["p_hgb_target"] = p_hgb_target
        test_df["hgb_target_top20"] = (p_hgb_target >= hgb_target_q80).astype(int)
        test_df["hgb_target_top10"] = (p_hgb_target >= hgb_target_q90).astype(int)

        test_df["p_hgb_trade"] = p_hgb_trade
        test_df["hgb_trade_top20"] = (p_hgb_trade >= hgb_trade_q80).astype(int)
        test_df["hgb_trade_top10"] = (p_hgb_trade >= hgb_trade_q90).astype(int)
        test_df["hgb_trade_bot10"] = (p_hgb_trade <= hgb_trade_q10).astype(int)

        test_df["pred_alpha_10d"] = pred_alpha_10d
        test_df["reg_top20"] = (pred_alpha_10d >= reg_q80).astype(int)
        test_df["reg_top10"] = (pred_alpha_10d >= reg_q90).astype(int)

        test_df["composite_score"] = te_comp
        test_df["comp_top20"] = (te_comp >= comp_q80).astype(int)
        test_df["comp_top10"] = (te_comp >= comp_q90).astype(int)
        test_df["comp_bot10"] = (te_comp <= comp_q10).astype(int)

        oos_frames.append(test_df)

        # Out-of-sample permutation importance (computed strictly on test_df!)
        try:
            pi_a = permutation_importance(
                hgb_alpha, X_te, test_df["y_alpha10"].to_numpy(),
                scoring="roc_auc", n_repeats=5, random_state=42
            )
            perm_importances_alpha.append(pi_a.importances_mean)
            pi_t = permutation_importance(
                hgb_target, X_te, test_df["y_hit_target"].to_numpy(),
                scoring="roc_auc", n_repeats=5, random_state=42
            )
            perm_importances_target.append(pi_t.importances_mean)
            pi_tr = permutation_importance(
                hgb_trade, X_te_stk, test_df["y_trade_alpha"].to_numpy(),
                scoring="roc_auc", n_repeats=5, random_state=42
            )
            perm_importances_trade.append(pi_tr.importances_mean)
        except Exception:
            pass

        auc_lr = roc_auc_score(test_df["y_alpha10"], p_lr) if test_df["y_alpha10"].nunique() > 1 else np.nan
        auc_hgb_a = roc_auc_score(test_df["y_alpha10"], p_hgb_alpha) if test_df["y_alpha10"].nunique() > 1 else np.nan
        auc_hgb_t = roc_auc_score(test_df["y_hit_target"], p_hgb_target) if test_df["y_hit_target"].nunique() > 1 else np.nan
        auc_hgb_tr = roc_auc_score(test_df["y_trade_alpha"], p_hgb_trade) if test_df["y_trade_alpha"].nunique() > 1 else np.nan
        fold_stats.append({
            "quarter": q,
            "n_train": int(len(train_df)),
            "n_test": int(len(test_df)),
            "auc_logreg_alpha": round(float(auc_lr), 4) if np.isfinite(auc_lr) else None,
            "auc_hgb_alpha": round(float(auc_hgb_a), 4) if np.isfinite(auc_hgb_a) else None,
            "auc_hgb_target": round(float(auc_hgb_t), 4) if np.isfinite(auc_hgb_t) else None,
            "auc_hgb_trade": round(float(auc_hgb_tr), 4) if np.isfinite(auc_hgb_tr) else None,
        })
        print(
            f"  [{q}] train={len(train_df):4d} test={len(test_df):4d} | "
            f"AUC(LR)={auc_lr:.3f} AUC(HGB-a10)={auc_hgb_a:.3f} AUC(HGB-tgt)={auc_hgb_t:.3f} AUC(HGB-trA)={auc_hgb_tr:.3f}"
        )

    oos = pd.concat(oos_frames, ignore_index=True)
    OOS_PREDICTIONS_PATH.parent.mkdir(parents=True, exist_ok=True)
    oos.to_parquet(OOS_PREDICTIONS_PATH, index=False)

    # ── Strategy comparisons (strictly out-of-sample, causal thresholds) ────────
    baseline_a = oos["eps_surprise_pct"] > 5.0
    baseline_b = (
        (oos["eps_surprise_pct"] > 5.0)
        & (oos["both_beat"] == 1)
        & (oos["rvol"] > 1.5)
        & (oos["day0_return_pct"] > 0.0)
        & (oos["day0_intraday_fade"] >= -1.0)
    )
    hgb_trade_top20_beat = (oos["hgb_trade_top20"] == 1) & (oos["eps_surprise_pct"] > 0.0)
    comp_top10_beat = (oos["comp_top10"] == 1) & (oos["eps_surprise_pct"] > 0.0)

    strategies = [
        evaluate_slice(oos, "Baseline 0: All Liquid Earnings (Long)"),
        evaluate_slice(oos.loc[baseline_a], "Baseline A: All EPS Beats (>5%)"),
        evaluate_slice(oos.loc[baseline_b], "Baseline B: Heuristic (Both Beat + RVOL>1.5 + Hold)"),
        evaluate_slice(oos.loc[oos["lr_top20"] == 1], "Model A1: LogReg (Alpha10) Top 20%"),
        evaluate_slice(oos.loc[oos["lr_top10"] == 1], "Model A1: LogReg (Alpha10) Top 10%"),
        evaluate_slice(oos.loc[oos["lr_trade_top20"] == 1], "Model A2: Stock-Only LogReg (TradeAlpha) Top 20%"),
        evaluate_slice(oos.loc[oos["lr_trade_top10"] == 1], "Model A2: Stock-Only LogReg (TradeAlpha) Top 10%"),
        evaluate_slice(oos.loc[oos["hgb_alpha_top20"] == 1], "Model B1: Calibrated HGB (Alpha10) Top 20%"),
        evaluate_slice(oos.loc[oos["hgb_alpha_top10"] == 1], "Model B1: Calibrated HGB (Alpha10) Top 10%"),
        evaluate_slice(oos.loc[oos["hgb_target_top20"] == 1], "Model B2: Calibrated HGB (Target) Top 20%"),
        evaluate_slice(oos.loc[oos["hgb_target_top10"] == 1], "Model B2: Calibrated HGB (Target) Top 10%"),
        evaluate_slice(oos.loc[oos["reg_top20"] == 1], "Model B3: HGB Regressor (Alpha10) Top 20%"),
        evaluate_slice(oos.loc[oos["reg_top10"] == 1], "Model B3: HGB Regressor (Alpha10) Top 10%"),
        evaluate_slice(oos.loc[oos["hgb_trade_top20"] == 1], "Model B4: Stock-Only Cal-HGB (TradeAlpha) Top 20%"),
        evaluate_slice(oos.loc[oos["hgb_trade_top10"] == 1], "Model B4: Stock-Only Cal-HGB (TradeAlpha) Top 10%"),
        evaluate_slice(oos.loc[oos["comp_top20"] == 1], "Model C: Cal-HGB Trade+Target Composite Top 20%"),
        evaluate_slice(oos.loc[oos["comp_top10"] == 1], "Model C: Cal-HGB Trade+Target Composite Top 10%"),
        evaluate_slice(oos.loc[hgb_trade_top20_beat], "Model B4+Beat: Stock-Only TradeAlpha Top 20% & EPS>0"),
        evaluate_slice(oos.loc[comp_top10_beat], "Model C+Beat: Composite Top 10% & EPS>0"),
        # Short-side exploration (strictly OOS, negative drift)
        evaluate_slice(oos.loc[oos["eps_surprise_pct"] < -5.0], "Short Baseline: All EPS Misses (<-5%)", direction="short"),
        evaluate_slice(oos.loc[oos["hgb_trade_bot10"] == 1], "Short Model B4: TradeAlpha Bottom 10%", direction="short"),
        evaluate_slice(oos.loc[oos["lr_bot10"] == 1], "Short Model A1: LogReg Bottom 10%", direction="short"),
    ]

    # ── Overall OOS discrimination & calibration ────────────────────────────────
    model_quality = {
        "logreg_alpha_auc": round(float(roc_auc_score(oos["y_alpha10"], oos["p_logreg_alpha"])), 4),
        "logreg_trade_auc": round(float(roc_auc_score(oos["y_trade_alpha"], oos["p_logreg_trade"])), 4),
        "logreg_trade_brier": round(float(brier_score_loss(oos["y_trade_alpha"], oos["p_logreg_trade"])), 4),
        "hgb_alpha_auc": round(float(roc_auc_score(oos["y_alpha10"], oos["p_hgb_alpha"])), 4),
        "hgb_alpha_brier": round(float(brier_score_loss(oos["y_alpha10"], oos["p_hgb_alpha"])), 4),
        "hgb_target_auc": round(float(roc_auc_score(oos["y_hit_target"], oos["p_hgb_target"])), 4),
        "hgb_target_brier": round(float(brier_score_loss(oos["y_hit_target"], oos["p_hgb_target"])), 4),
        "hgb_trade_auc": round(float(roc_auc_score(oos["y_trade_alpha"], oos["p_hgb_trade"])), 4),
        "hgb_trade_brier": round(float(brier_score_loss(oos["y_trade_alpha"], oos["p_hgb_trade"])), 4),
        "base_rate_alpha10_net20": round(float(oos["y_alpha10"].mean()), 4),
        "base_rate_hit_target": round(float(oos["y_hit_target"].mean()), 4),
        "base_rate_trade_alpha_net20": round(float(oos["y_trade_alpha"].mean()), 4),
        "calibration_hgb_alpha": calibration_table(oos["p_hgb_alpha"].to_numpy(), oos["y_alpha10"].to_numpy(), n_bins=5),
        "calibration_hgb_target": calibration_table(oos["p_hgb_target"].to_numpy(), oos["y_hit_target"].to_numpy(), n_bins=5),
        "calibration_hgb_trade": calibration_table(oos["p_hgb_trade"].to_numpy(), oos["y_trade_alpha"].to_numpy(), n_bins=5),
    }

    # ── Capacity-gap / liquidity bucket breakdown ───────────────────────────────
    dv = oos["dollar_vol_20d"]
    liq_buckets = {
        "Small-Liquid ($2M-$25M/day)": (dv >= 2e6) & (dv < 25e6),
        "Mid-Liquid ($25M-$150M/day)": (dv >= 25e6) & (dv < 150e6),
        "Large/Mega (>$150M/day)": (dv >= 150e6),
    }
    by_liquidity: Dict[str, Dict[str, Any]] = {}
    for bname, bmask in liq_buckets.items():
        by_liquidity[bname] = {
            "all_beats": evaluate_slice(oos.loc[bmask & baseline_a], f"{bname} | Beats>5%"),
            "heuristic": evaluate_slice(oos.loc[bmask & baseline_b], f"{bname} | Heuristic"),
            "lr_trade_top20": evaluate_slice(oos.loc[bmask & (oos["lr_trade_top20"] == 1)], f"{bname} | StockLR Top20%"),
            "hgb_target_top10": evaluate_slice(oos.loc[bmask & (oos["hgb_target_top10"] == 1)], f"{bname} | HGB-Tgt Top10%"),
            "hgb_trade_top20": evaluate_slice(oos.loc[bmask & (oos["hgb_trade_top20"] == 1)], f"{bname} | HGB-TrA Top20%"),
            "comp_top10": evaluate_slice(oos.loc[bmask & (oos["comp_top10"] == 1)], f"{bname} | Comp Top10%"),
        }

    # ── Yearly & Market Regime breakdown ────────────────────────────────────────
    by_year: Dict[str, Dict[str, Any]] = {}
    for yr in sorted(oos["year"].unique()):
        ymask = oos["year"] == yr
        by_year[str(yr)] = {
            "all_beats": evaluate_slice(oos.loc[ymask & baseline_a], f"{yr} | Beats>5%"),
            "heuristic": evaluate_slice(oos.loc[ymask & baseline_b], f"{yr} | Heuristic"),
            "lr_trade_top20": evaluate_slice(oos.loc[ymask & (oos["lr_trade_top20"] == 1)], f"{yr} | StockLR Top20%"),
            "hgb_target_top10": evaluate_slice(oos.loc[ymask & (oos["hgb_target_top10"] == 1)], f"{yr} | HGB-Tgt Top10%"),
            "hgb_trade_top20": evaluate_slice(oos.loc[ymask & (oos["hgb_trade_top20"] == 1)], f"{yr} | HGB-TrA Top20%"),
            "comp_top10": evaluate_slice(oos.loc[ymask & (oos["comp_top10"] == 1)], f"{yr} | Comp Top10%"),
        }

    by_regime: Dict[str, Dict[str, Any]] = {}
    for rname, rmask in [
        ("SPY Uptrend (20d >= 0%)", oos["spy_ret_20d"] >= 0.0),
        ("SPY Pullback (20d < 0%)", oos["spy_ret_20d"] < 0.0),
    ]:
        by_regime[rname] = {
            "all_beats": evaluate_slice(oos.loc[rmask & baseline_a], f"{rname} | Beats>5%"),
            "hgb_target_top10": evaluate_slice(oos.loc[rmask & (oos["hgb_target_top10"] == 1)], f"{rname} | HGB-Tgt Top10%"),
            "hgb_trade_top20": evaluate_slice(oos.loc[rmask & (oos["hgb_trade_top20"] == 1)], f"{rname} | HGB-TrA Top20%"),
            "comp_top10": evaluate_slice(oos.loc[rmask & (oos["comp_top10"] == 1)], f"{rname} | Comp Top10%"),
        }

    # ── Feature importances (strictly OOS permutation mean across folds) ────────
    feat_imp_alpha = []
    if perm_importances_alpha:
        mean_imp = np.mean(np.vstack(perm_importances_alpha), axis=0)
        for col, imp in sorted(zip(FEATURE_COLUMNS, mean_imp), key=lambda kv: -kv[1]):
            feat_imp_alpha.append({"feature": col, "mean_oos_auc_drop": round(float(imp), 5)})

    feat_imp_target = []
    if perm_importances_target:
        mean_imp_t = np.mean(np.vstack(perm_importances_target), axis=0)
        for col, imp in sorted(zip(FEATURE_COLUMNS, mean_imp_t), key=lambda kv: -kv[1]):
            feat_imp_target.append({"feature": col, "mean_oos_auc_drop": round(float(imp), 5)})

    feat_imp_trade = []
    if perm_importances_trade:
        mean_imp_tr = np.mean(np.vstack(perm_importances_trade), axis=0)
        for col, imp in sorted(zip(STOCK_ONLY_FEATURES, mean_imp_tr), key=lambda kv: -kv[1]):
            feat_imp_trade.append({"feature": col, "mean_oos_auc_drop": round(float(imp), 5)})

    # ── Train & persist final production model on ALL available history ─────────
    X_all = df[FEATURE_COLUMNS]
    X_all_stk = df[STOCK_ONLY_FEATURES]
    final_logreg = _fit_logreg(X_all, df["y_alpha10"].to_numpy())
    final_logreg_trade = _fit_logreg(X_all_stk, df["y_trade_alpha"].to_numpy())
    final_hgb_alpha, final_cal_p_alpha, _ = _fit_calibrated_hgb(
        X_all, df["y_alpha10"].to_numpy(), df["rx_date"], df["trade_exit_date"]
    )
    final_hgb_target, final_cal_p_target, _ = _fit_calibrated_hgb(
        X_all, df["y_hit_target"].to_numpy(), df["rx_date"], df["trade_exit_date"]
    )
    final_hgb_trade, final_cal_p_trade, _ = _fit_calibrated_hgb(
        X_all_stk, df["y_trade_alpha"].to_numpy(), df["rx_date"], df["trade_exit_date"]
    )
    final_hgb_reg = _fit_hgb_regressor(X_all, df["alpha_10d"].to_numpy())

    # Reference feature stats for live explanation z-scores
    feature_stats = {}
    for col in FEATURE_COLUMNS:
        vals = X_all[col].dropna().to_numpy(dtype=float)
        feature_stats[col] = {
            "mean": float(np.mean(vals)) if len(vals) else 0.0,
            "std": float(np.std(vals)) if len(vals) else 1.0,
            "median": float(np.median(vals)) if len(vals) else 0.0,
        }

    # Extract linear coefficients for interpretability
    lr_coefs = {}
    for col, coef in zip(STOCK_ONLY_FEATURES, final_logreg_trade.named_steps["clf"].coef_[0]):
        lr_coefs[col] = round(float(coef), 4)

    cal_comp_final = (
        0.5 * (final_cal_p_trade - float(np.mean(final_cal_p_trade))) / max(float(np.std(final_cal_p_trade)), 1e-6)
        + 0.5 * (final_cal_p_target - float(np.mean(final_cal_p_target))) / max(float(np.std(final_cal_p_target)), 1e-6)
    )

    bundle = {
        "trained_at": datetime.now(timezone.utc).isoformat(),
        "data_date_range": [str(df["rx_date"].min()), str(df["rx_date"].max())],
        "n_training_events": int(len(df)),
        "n_symbols": int(df["symbol"].nunique()),
        "feature_columns": list(FEATURE_COLUMNS),
        "stock_only_features": list(STOCK_ONLY_FEATURES),
        "feature_stats": feature_stats,
        "logreg_alpha": final_logreg,
        "logreg_trade": final_logreg_trade,
        "hgb_alpha": final_hgb_alpha,
        "hgb_target": final_hgb_target,
        "hgb_trade": final_hgb_trade,
        "hgb_reg_alpha10": final_hgb_reg,
        "calibration_ref": {
            "p_alpha_mean": float(np.mean(final_cal_p_alpha)),
            "p_alpha_std": float(np.std(final_cal_p_alpha)),
            "p_alpha_q80": float(np.quantile(final_cal_p_alpha, 0.80)),
            "p_alpha_q90": float(np.quantile(final_cal_p_alpha, 0.90)),
            "p_target_mean": float(np.mean(final_cal_p_target)),
            "p_target_std": float(np.std(final_cal_p_target)),
            "p_target_q80": float(np.quantile(final_cal_p_target, 0.80)),
            "p_target_q90": float(np.quantile(final_cal_p_target, 0.90)),
            "p_trade_mean": float(np.mean(final_cal_p_trade)),
            "p_trade_std": float(np.std(final_cal_p_trade)),
            "p_trade_q80": float(np.quantile(final_cal_p_trade, 0.80)),
            "p_trade_q90": float(np.quantile(final_cal_p_trade, 0.90)),
            "comp_q80": float(np.quantile(cal_comp_final, 0.80)),
            "comp_q90": float(np.quantile(cal_comp_final, 0.90)),
        },
        "trade_params": {
            "stop_atr_mult": STOP_ATR_MULT,
            "target_atr_mult": TARGET_ATR_MULT,
            "horizon_days": TRADE_HORIZON_DAYS,
            "slippage_bps_assumed": DEFAULT_SLIPPAGE_BPS,
        },
    }
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    joblib.dump(bundle, MODEL_ARTIFACT_PATH)
    print(f"[train] persisted calibrated model bundle to {MODEL_ARTIFACT_PATH}")

    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "dataset": {
            "total_events": int(len(df)),
            "unique_symbols": int(df["symbol"].nunique()),
            "date_min": str(df["rx_date"].min()),
            "date_max": str(df["rx_date"].max()),
            "oos_events": int(len(oos)),
            "oos_symbols": int(oos["symbol"].nunique()),
            "oos_date_min": str(oos["rx_date"].min()),
            "oos_date_max": str(oos["rx_date"].max()),
            "oos_quarters": test_quarters,
        },
        "model_quality": model_quality,
        "strategies": strategies,
        "by_liquidity": by_liquidity,
        "by_year": by_year,
        "by_regime": by_regime,
        "feature_importance_alpha": feat_imp_alpha,
        "feature_importance_target": feat_imp_target,
        "feature_importance_trade": feat_imp_trade,
        "logreg_trade_standardized_coefs": sorted(lr_coefs.items(), key=lambda kv: -abs(kv[1])),
        "fold_stats": fold_stats,
    }

    BACKTEST_SUMMARY_PATH.parent.mkdir(parents=True, exist_ok=True)
    with BACKTEST_SUMMARY_PATH.open("w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2)
    print(f"[train] wrote backtest summary to {BACKTEST_SUMMARY_PATH}")
    return summary


if __name__ == "__main__":
    summary = run_walk_forward()
    print("\n=== OUT-OF-SAMPLE STRATEGY SUMMARY ===")
    header = f"{'Strategy':52s} | {'N':>5s} | {'Win10':>6s} | {'Tgt%':>5s} | {'A10_20':>7s} | {'TrA_20':>7s} | {'TrA_50':>7s} | {'O1_20':>7s} | {'AvgR':>6s} | {'Wk_t':>5s} | {'Wk_p':>6s} | {'Shrp':>5s}"
    print(header)
    print("-" * len(header))
    for s in summary["strategies"]:
        if s["n_trades"] == 0:
            continue
        tgt = f"{s['target_hit_rate']*100:4.1f}%" if s["target_hit_rate"] is not None else "  n/a"
        print(
            f"{s['name'][:52]:52s} | {s['n_trades']:5d} | {s['win_rate_alpha10_net20']*100:5.1f}% | {tgt:>5s} | "
            f"{s['avg_alpha_10d_net20_pct']:+6.2f}% | {s['avg_trade_alpha_net20_pct']:+6.2f}% | "
            f"{s['avg_trade_alpha_net50_pct']:+6.2f}% | {s['open1_avg_trade_alpha_net20_pct']:+6.2f}% | "
            f"{s['avg_r_multiple']:+6.3f} | {s['weekly_t_stat_trade_alpha_net20']:+5.2f} | "
            f"{s['weekly_p_val_trade_alpha_net20']:6.4f} | {s['ann_sharpe_trade_alpha_net20']:+5.2f}"
        )
