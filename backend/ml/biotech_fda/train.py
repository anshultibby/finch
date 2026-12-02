"""
Training, temporal calibration, and strict out-of-sample evaluation for
Engine 2: Calibrated Biotech Clinical Trial & FDA Outcome Odds Model.

Trains and evaluates 4 zero-leakage models:
  1. trial_completion         (Target A: P2/P3 Completed vs Failed/Terminated)
  2. phase3_fda_approval      (Target B1: Novel US P3 -> First FDA Approval within 5y, drug-disjoint)
  3. phase3_completed_fda     (Target B3: Completed Novel US P3 not yet approved -> FDA Approval within 3y)
  4. phase2_advancement       (Target C: Novel US P2 -> Phase 3 or FDA Approval within 4y, drug-disjoint)

Plus unique-drug-program evaluation (Target B2), expanding-window temporal CV,
therapeutic-area breakdown, calibration reliability bins, permutation importances,
and a leakage ablation check proving why `enrollment` must be excluded at start.
"""

from __future__ import annotations

import json
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
from scipy.special import expit, logit
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.impute import SimpleImputer
from sklearn.inspection import permutation_importance
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    average_precision_score,
    brier_score_loss,
    log_loss,
    roc_auc_score,
)
from sklearn.model_selection import GroupKFold
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from . import ARTIFACTS_DIR, CACHE_DIR, RESEARCH_DIR
from .calibration import TemporalCalibratedModel
from .data_pipeline import build_datasets
from .features import build_feature_matrix

warnings.filterwarnings("ignore", category=FutureWarning)


# ---------------------------------------------------------------------------
# Metrics, Bootstrap CIs, Calibration Reliability Table, TA Breakdown
# ---------------------------------------------------------------------------

def compute_ece(y_true: np.ndarray, y_prob: np.ndarray, n_bins: int = 10) -> float:
    """Expected Calibration Error (quantile bins)."""
    y_true = np.asarray(y_true, dtype=float)
    y_prob = np.asarray(y_prob, dtype=float)
    quantiles = np.linspace(0.0, 1.0, n_bins + 1)
    edges = np.unique(np.quantile(y_prob, quantiles))
    if len(edges) <= 2:
        return float(abs(y_true.mean() - y_prob.mean()))
    ece = 0.0
    n = len(y_true)
    for i in range(len(edges) - 1):
        lo, hi = edges[i], edges[i + 1]
        mask = (y_prob >= lo) & (y_prob <= hi if i == len(edges) - 2 else y_prob < hi)
        if mask.sum() == 0:
            continue
        ece += (mask.sum() / n) * abs(y_true[mask].mean() - y_prob[mask].mean())
    return float(ece)


def calibration_table(y_true: np.ndarray, y_prob: np.ndarray, n_bins: int = 5) -> list[dict[str, Any]]:
    """Compute predicted probability bins vs observed empirical hit rate."""
    df_c = pd.DataFrame({"y": y_true, "p": y_prob})
    try:
        df_c["bin"] = pd.qcut(df_c["p"], q=n_bins, duplicates="drop")
    except ValueError:
        df_c["bin"] = pd.cut(df_c["p"], bins=n_bins, duplicates="drop")
    rows = []
    for idx, (b, grp) in enumerate(df_c.groupby("bin", observed=False), start=1):
        if len(grp) == 0:
            continue
        pred_mean = float(grp["p"].mean())
        obs_rate = float(grp["y"].mean())
        rows.append({
            "bin": idx,
            "range": f"{grp['p'].min():.3f}-{grp['p'].max():.3f}",
            "n": int(len(grp)),
            "pred_mean": round(pred_mean, 4),
            "obs_rate": round(obs_rate, 4),
            "diff": round(obs_rate - pred_mean, 4),
        })
    return rows


def bootstrap_auc_ci(y_true: np.ndarray, y_prob: np.ndarray, n_boot: int = 400, seed: int = 42) -> tuple[float, float]:
    rng = np.random.default_rng(seed)
    n = len(y_true)
    aucs = []
    for _ in range(n_boot):
        idx = rng.integers(0, n, size=n)
        yt = y_true[idx]
        if len(np.unique(yt)) < 2:
            continue
        aucs.append(roc_auc_score(yt, y_prob[idx]))
    if not aucs:
        return (np.nan, np.nan)
    return (float(np.percentile(aucs, 2.5)), float(np.percentile(aucs, 97.5)))


def evaluate_predictions(
    y_true: np.ndarray,
    y_prob: np.ndarray,
    train_base_rate: float,
    with_ci: bool = False,
) -> dict[str, Any]:
    y_true = np.asarray(y_true, dtype=float)
    y_prob = np.clip(np.asarray(y_prob, dtype=float), 1e-6, 1.0 - 1e-6)
    base_probs = np.full_like(y_prob, np.clip(train_base_rate, 1e-6, 1.0 - 1e-6))

    roc = float(roc_auc_score(y_true, y_prob)) if len(np.unique(y_true)) > 1 else np.nan
    pr = float(average_precision_score(y_true, y_prob)) if len(np.unique(y_true)) > 1 else np.nan
    brier = float(brier_score_loss(y_true, y_prob))
    brier_base = float(brier_score_loss(y_true, base_probs))
    bss = float(1.0 - brier / brier_base) if brier_base > 0 else 0.0
    ll = float(log_loss(y_true, y_prob, labels=[0, 1]))
    ll_base = float(log_loss(y_true, base_probs, labels=[0, 1]))
    ll_skill = float(1.0 - ll / ll_base) if ll_base > 0 else 0.0
    ece = compute_ece(y_true, y_prob, n_bins=min(10, max(5, len(y_true) // 60)))

    res: dict[str, Any] = {
        "n": int(len(y_true)),
        "pos_rate": round(float(y_true.mean()), 4),
        "pred_mean": round(float(y_prob.mean()), 4),
        "roc_auc": round(roc, 4),
        "pr_auc": round(pr, 4),
        "brier": round(brier, 4),
        "brier_skill_vs_base": round(bss, 4),
        "log_loss": round(ll, 4),
        "log_loss_skill_vs_base": round(ll_skill, 4),
        "ece": round(ece, 4),
    }
    if with_ci and not np.isnan(roc):
        lo, hi = bootstrap_auc_ci(y_true, y_prob)
        res["roc_auc_ci95"] = [round(lo, 4), round(hi, 4)]
    return res


def therapeutic_area_breakdown(
    y_true: np.ndarray,
    y_prob: np.ndarray,
    primary_ta: pd.Series,
    train_base_rate: float,
) -> list[dict[str, Any]]:
    df_b = pd.DataFrame({"y": y_true, "p": y_prob, "ta": primary_ta.values})
    out = []
    for ta, grp in df_b.groupby("ta"):
        if len(grp) < 15:
            continue
        yt = grp["y"].values
        yp = grp["p"].values
        roc = float(roc_auc_score(yt, yp)) if len(np.unique(yt)) > 1 else np.nan
        brier = float(brier_score_loss(yt, yp))
        brier_ta_base = float(brier_score_loss(yt, np.full_like(yp, train_base_rate)))
        out.append({
            "therapeutic_area": str(ta),
            "n": int(len(grp)),
            "obs_rate": round(float(yt.mean()), 4),
            "pred_mean": round(float(yp.mean()), 4),
            "roc_auc": round(roc, 4) if not np.isnan(roc) else None,
            "brier": round(brier, 4),
            "bss_vs_global_base": round(float(1.0 - brier / brier_ta_base), 4) if brier_ta_base > 0 else 0.0,
        })
    out.sort(key=lambda r: -r["n"])
    return out


# ---------------------------------------------------------------------------
# Stratified Phase x TA Base-Rate Lookup Baseline
# ---------------------------------------------------------------------------

def fit_ta_phase_baseline(
    y_train: np.ndarray,
    ta_train: pd.Series,
    phase_train: pd.Series,
    prior_weight: float = 15.0,
) -> tuple[float, dict[tuple[str, str], float], dict[str, float]]:
    global_rate = float(np.mean(y_train))
    df_t = pd.DataFrame({"y": y_train, "ta": ta_train.values, "phase": phase_train.values})
    ta_rates = {}
    for ta, g in df_t.groupby("ta"):
        ta_rates[str(ta)] = float((g["y"].sum() + prior_weight * global_rate) / (len(g) + prior_weight))
    cell_rates = {}
    for (ph, ta), g in df_t.groupby(["phase", "ta"]):
        ta_prior = ta_rates.get(str(ta), global_rate)
        cell_rates[(str(ph), str(ta))] = float((g["y"].sum() + prior_weight * ta_prior) / (len(g) + prior_weight))
    return global_rate, cell_rates, ta_rates


def predict_ta_phase_baseline(
    ta_series: pd.Series,
    phase_series: pd.Series,
    global_rate: float,
    cell_rates: dict[tuple[str, str], float],
    ta_rates: dict[str, float],
) -> np.ndarray:
    preds = []
    for ph, ta in zip(phase_series.values, ta_series.values):
        p = cell_rates.get((str(ph), str(ta)), ta_rates.get(str(ta), global_rate))
        preds.append(p)
    return np.asarray(preds, dtype=np.float64)


# ---------------------------------------------------------------------------
# Generic Training + Temporal Calibration Routine
# ---------------------------------------------------------------------------

def train_and_evaluate_task(
    task_name: str,
    df_task: pd.DataFrame,
    target_col: str,
    split_col: str,  # "train" / "val" / "test"
    *,
    include_post_completion: bool = False,
    drop_cols: list[str] | None = None,
) -> dict[str, Any]:
    """Train Dummy, TA/Phase Base Rate, LogReg, Calibrated HGB, and Calibrated Blend."""
    X_all, ta_all = build_feature_matrix(
        df_task,
        include_post_completion=include_post_completion,
        drop_cols=drop_cols,
    )
    y_all = df_task[target_col].astype(int).values
    phase_all = df_task["phase"]
    splits = df_task[split_col].values

    m_tr = splits == "train"
    m_va = splits == "val"
    m_te = splits == "test"

    X_tr, y_tr = X_all.loc[m_tr], y_all[m_tr]
    X_va, y_va = X_all.loc[m_va], y_all[m_va]
    X_te, y_te = X_all.loc[m_te], y_all[m_te]

    ta_tr, ta_va, ta_te = ta_all.loc[m_tr], ta_all.loc[m_va], ta_all.loc[m_te]
    ph_tr, ph_va, ph_te = phase_all.loc[m_tr], phase_all.loc[m_va], phase_all.loc[m_te]

    train_base_rate = float(y_tr.mean())
    print(
        f"\n================ {task_name} ================\n"
        f"  Train: n={len(y_tr)} (pos={train_base_rate:.3f}) | "
        f"Val: n={len(y_va)} (pos={y_va.mean():.3f}) | "
        f"Test (OOS): n={len(y_te)} (pos={y_te.mean():.3f}) | "
        f"Features: {X_all.shape[1]}"
    )

    # 1. Baseline 0: Overall base rate
    p_te_dummy = np.full(len(y_te), train_base_rate)
    m_dummy = evaluate_predictions(y_te, p_te_dummy, train_base_rate)

    # 2. Baseline 1: Phase x Therapeutic-Area smoothed base rate
    g_rate, cell_rates, ta_rates = fit_ta_phase_baseline(y_tr, ta_tr, ph_tr)
    p_te_tab = predict_ta_phase_baseline(ta_te, ph_te, g_rate, cell_rates, ta_rates)
    m_tab = evaluate_predictions(y_te, p_te_tab, train_base_rate, with_ci=True)

    # 3. Model 1: Regularized Logistic Regression (C selected strictly via 5-fold GroupKFold inside Train)
    groups_tr = df_task.loc[m_tr, "drug_cluster_id"].values
    gkf = GroupKFold(n_splits=5)
    folds = list(gkf.split(X_tr, y_tr, groups_tr))

    best_lr_c = 0.1
    best_lr_cv_ll = np.inf
    best_lr_oof = None
    for c_val in (0.005, 0.02, 0.05, 0.1, 0.3, 1.0):
        oof = np.zeros(len(y_tr), dtype=np.float64)
        for tr_i, va_i in folds:
            pipe = Pipeline([
                ("imputer", SimpleImputer(strategy="median")),
                ("scaler", StandardScaler()),
                ("clf", LogisticRegression(C=c_val, max_iter=1000, solver="lbfgs")),
            ])
            pipe.fit(X_tr.iloc[tr_i], y_tr[tr_i])
            oof[va_i] = pipe.predict_proba(X_tr.iloc[va_i])[:, 1]
        ll_cv = log_loss(y_tr, oof, labels=[0, 1])
        if ll_cv < best_lr_cv_ll:
            best_lr_cv_ll = ll_cv
            best_lr_c = c_val
            best_lr_oof = oof

    best_lr = Pipeline([
        ("imputer", SimpleImputer(strategy="median")),
        ("scaler", StandardScaler()),
        ("clf", LogisticRegression(C=best_lr_c, max_iter=1000, solver="lbfgs")),
    ])
    best_lr.fit(X_tr, y_tr)

    lr_raw = TemporalCalibratedModel([best_lr], method="none", feature_names=list(X_all.columns))
    lr_sig = TemporalCalibratedModel([best_lr], method="sigmoid", feature_names=list(X_all.columns)).fit_calibrator(X_va, y_va)
    p_te_lr_raw = lr_raw.predict_proba(X_te)[:, 1]
    p_te_lr_sig = lr_sig.predict_proba(X_te)[:, 1]
    m_lr_raw = evaluate_predictions(y_te, p_te_lr_raw, train_base_rate, with_ci=True)
    m_lr_sig = evaluate_predictions(y_te, p_te_lr_sig, train_base_rate, with_ci=True)

    # 4. Model 2: Regularized HistGradientBoostingClassifier (tuned strictly via 5-fold GroupKFold inside Train)
    hgb_grid = [
        {"max_depth": 3, "max_leaf_nodes": 12, "min_samples_leaf": 30, "l2_regularization": 5.0, "learning_rate": 0.03, "max_iter": 220},
        {"max_depth": 4, "max_leaf_nodes": 18, "min_samples_leaf": 40, "l2_regularization": 8.0, "learning_rate": 0.03, "max_iter": 250},
        {"max_depth": 3, "max_leaf_nodes": 15, "min_samples_leaf": 20, "l2_regularization": 2.0, "learning_rate": 0.04, "max_iter": 200},
        {"max_depth": 5, "max_leaf_nodes": 24, "min_samples_leaf": 50, "l2_regularization": 10.0, "learning_rate": 0.03, "max_iter": 280},
    ]
    best_hgb_cfg = hgb_grid[0]
    best_hgb_cv_ll = np.inf
    best_hgb_oof = None
    for cfg in hgb_grid:
        oof = np.zeros(len(y_tr), dtype=np.float64)
        for tr_i, va_i in folds:
            clf = HistGradientBoostingClassifier(random_state=42, early_stopping=False, **cfg)
            clf.fit(X_tr.iloc[tr_i], y_tr[tr_i])
            oof[va_i] = clf.predict_proba(X_tr.iloc[va_i])[:, 1]
        ll_cv = log_loss(y_tr, oof, labels=[0, 1])
        if ll_cv < best_hgb_cv_ll:
            best_hgb_cv_ll = ll_cv
            best_hgb_cfg = cfg
            best_hgb_oof = oof

    best_hgb = HistGradientBoostingClassifier(random_state=42, early_stopping=False, **best_hgb_cfg)
    best_hgb.fit(X_tr, y_tr)

    # Post-hoc temporal calibration on Val: compare raw, Platt sigmoid, Isotonic
    hgb_raw = TemporalCalibratedModel([best_hgb], method="none", feature_names=list(X_all.columns))
    hgb_sig = TemporalCalibratedModel([best_hgb], method="sigmoid", feature_names=list(X_all.columns)).fit_calibrator(X_va, y_va)
    hgb_iso = TemporalCalibratedModel([best_hgb], method="isotonic", feature_names=list(X_all.columns)).fit_calibrator(X_va, y_va)

    # Blend (HGB + LogReg) - weights chosen strictly on Train GroupKFold OOF log-loss!
    best_w = 0.5
    best_blend_cv_ll = np.inf
    for w in (0.0, 0.25, 0.4, 0.5, 0.65, 0.8, 1.0):
        p_b = w * best_hgb_oof + (1.0 - w) * best_lr_oof
        ll_b = log_loss(y_tr, p_b, labels=[0, 1])
        if ll_b < best_blend_cv_ll:
            best_blend_cv_ll = ll_b
            best_w = w
    blend_sig = TemporalCalibratedModel(
        [best_hgb, best_lr],
        weights=[best_w, 1.0 - best_w],
        method="sigmoid",
        feature_names=list(X_all.columns),
    ).fit_calibrator(X_va, y_va)

    p_te_hgb_raw = hgb_raw.predict_proba(X_te)[:, 1]
    p_te_hgb_sig = hgb_sig.predict_proba(X_te)[:, 1]
    p_te_hgb_iso = hgb_iso.predict_proba(X_te)[:, 1]
    p_te_blend_sig = blend_sig.predict_proba(X_te)[:, 1]

    m_hgb_raw = evaluate_predictions(y_te, p_te_hgb_raw, train_base_rate, with_ci=True)
    m_hgb_sig = evaluate_predictions(y_te, p_te_hgb_sig, train_base_rate, with_ci=True)
    m_hgb_iso = evaluate_predictions(y_te, p_te_hgb_iso, train_base_rate, with_ci=True)
    m_blend_sig = evaluate_predictions(y_te, p_te_blend_sig, train_base_rate, with_ci=True)

    # Select champion strictly by Train GroupKFold CV log-loss (zero peeking at Test!)
    cv_candidates = [
        ("calibrated_logreg_sigmoid", lr_sig, best_lr_cv_ll),
        ("calibrated_hgb_sigmoid", hgb_sig, best_hgb_cv_ll),
        ("calibrated_blend_sigmoid", blend_sig, best_blend_cv_ll),
    ]
    champ_name, champ_model, _ = min(cv_candidates, key=lambda x: x[2])
    p_te_champ = champ_model.predict_proba(X_te)[:, 1]

    # Calibration table (quintiles, plus deciles if n >= 1000)
    cal_5 = calibration_table(y_te, p_te_champ, n_bins=5)
    cal_10 = calibration_table(y_te, p_te_champ, n_bins=10) if len(y_te) >= 1000 else []

    # Permutation feature importances on OOS Test set (ROC-AUC drop)
    def _auc_scorer(est: Any, X_eval: pd.DataFrame, y_eval: np.ndarray) -> float:
        return float(roc_auc_score(y_eval, est.predict_proba(X_eval)[:, 1]))

    perm = permutation_importance(
        champ_model,
        X_te,
        y_te,
        scoring=_auc_scorer,
        n_repeats=5,
        random_state=42,
        n_jobs=1,
    )
    order = np.argsort(perm.importances_mean)[::-1]
    top_importances = [
        {
            "feature": str(X_all.columns[idx]),
            "auc_drop_mean": round(float(perm.importances_mean[idx]), 5),
            "auc_drop_std": round(float(perm.importances_std[idx]), 5),
        }
        for idx in order[:18]
    ]

    # Therapeutic area breakdown on OOS Test
    ta_break = therapeutic_area_breakdown(y_te, p_te_champ, ta_te, train_base_rate)

    # Print concise comparison table
    for label, m in [
        ("Base-Rate Dummy", m_dummy),
        ("Phase x TA Base Rate", m_tab),
        ("LogReg (raw)", m_lr_raw),
        ("LogReg (Platt cal)", m_lr_sig),
        ("HGB (raw)", m_hgb_raw),
        ("HGB (Platt cal)", m_hgb_sig),
        ("HGB (Isotonic cal)", m_hgb_iso),
        ("Blend HGB+LR (Platt)", m_blend_sig),
    ]:
        print(
            f"  {label:22s} | AUC={m['roc_auc']:.4f} | PR={m['pr_auc']:.4f} | "
            f"Brier={m['brier']:.4f} (BSS={m['brier_skill_vs_base']:+.4f}) | "
            f"LL={m['log_loss']:.4f} | ECE={m['ece']:.4f}"
        )
    print(f"  --> Val-selected Champion: {champ_name}")

    return {
        "task_name": task_name,
        "champion_name": champ_name,
        "champion_model": champ_model,
        "logreg_model": best_lr,
        "hgb_model": best_hgb,
        "hgb_config": best_hgb_cfg,
        "blend_hgb_weight": best_w,
        "feature_names": list(X_all.columns),
        "global_base_rate_train": round(train_base_rate, 4),
        "ta_base_rates_train": {k: round(v, 4) for k, v in ta_rates.items()},
        "cell_base_rates_train": {f"{ph}__{ta}": round(v, 4) for (ph, ta), v in cell_rates.items()},
        "splits": {
            "train_n": int(len(y_tr)),
            "train_pos_rate": round(float(y_tr.mean()), 4),
            "val_n": int(len(y_va)),
            "val_pos_rate": round(float(y_va.mean()), 4),
            "test_n": int(len(y_te)),
            "test_pos_rate": round(float(y_te.mean()), 4),
        },
        "metrics_oos": {
            "base_rate_dummy": m_dummy,
            "phase_ta_base_rate": m_tab,
            "logreg_raw": m_lr_raw,
            "logreg_calibrated": m_lr_sig,
            "hgb_raw": m_hgb_raw,
            "hgb_calibrated_sigmoid": m_hgb_sig,
            "hgb_calibrated_isotonic": m_hgb_iso,
            "blend_calibrated_sigmoid": m_blend_sig,
        },
        "calibration_quintiles": cal_5,
        "calibration_deciles": cal_10,
        "top_permutation_importances": top_importances,
        "therapeutic_area_breakdown": ta_break,
    }


def assign_drug_disjoint_temporal_split(
    df: pd.DataFrame,
    date_col: str,
    train_end_year: int,
    val_end_year: int,
    test_end_year: int,
    min_year: int = 2012,
) -> pd.DataFrame:
    """
    Assign each drug_cluster_id to train / val / test based on its EARLIEST
    trial date in `date_col`, guaranteeing 0% drug overlap across splits!
    """
    sub = df[df[date_col].notna()].copy()
    sub["_yr"] = sub[date_col].dt.year
    sub = sub[(sub["_yr"] >= min_year) & (sub["_yr"] <= test_end_year)].copy()

    # Determine each drug cluster's earliest appearance year
    cluster_first_yr = sub.groupby("drug_cluster_id")["_yr"].min()
    sub["_cluster_first_yr"] = sub["drug_cluster_id"].map(cluster_first_yr)

    # Keep trials consistent with cluster split (drop a cluster's future trials from train
    # if they happened after train_end_year, so train never peeks into val/test dates!)
    splits = []
    keep_mask = []
    for yr, cyr in zip(sub["_yr"], sub["_cluster_first_yr"]):
        if cyr <= train_end_year:
            if yr <= train_end_year:
                splits.append("train")
                keep_mask.append(True)
            else:
                # Drug already seen in train; drop its later trials from val/test to prevent drug leakage!
                splits.append("drop")
                keep_mask.append(False)
        elif cyr <= val_end_year:
            if yr <= val_end_year:
                splits.append("val")
                keep_mask.append(True)
            else:
                splits.append("drop")
                keep_mask.append(False)
        else:
            splits.append("test")
            keep_mask.append(True)

    sub["split"] = splits
    sub = sub[keep_mask].copy()
    sub = sub.drop(columns=["_yr", "_cluster_first_yr"])

    # Verify zero overlap
    tr_c = set(sub.loc[sub["split"] == "train", "drug_cluster_id"])
    va_c = set(sub.loc[sub["split"] == "val", "drug_cluster_id"])
    te_c = set(sub.loc[sub["split"] == "test", "drug_cluster_id"])
    assert len(tr_c & te_c) == 0, "Drug cluster overlap between train and test!"
    assert len(va_c & te_c) == 0, "Drug cluster overlap between val and test!"
    return sub


def run_expanding_window_cv(
    df_task: pd.DataFrame,
    target_col: str,
    date_col: str,
    test_years: list[int],
    *,
    drug_disjoint: bool = True,
    include_post_completion: bool = False,
    drop_cols: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Run expanding-window temporal CV across multiple out-of-sample test years."""
    X_all, _ = build_feature_matrix(
        df_task,
        include_post_completion=include_post_completion,
        drop_cols=drop_cols,
    )
    y_all = df_task[target_col].astype(int).values
    yrs = df_task[date_col].dt.year.values
    clusters = df_task["drug_cluster_id"].values

    results = []
    for ty in test_years:
        m_tr = yrs < (ty - 1)
        m_va = yrs == (ty - 1)
        m_te = yrs == ty
        if drug_disjoint:
            seen = set(clusters[m_tr | m_va])
            m_te = m_te & np.array([c not in seen for c in clusters])
        if m_tr.sum() < 150 or m_va.sum() < 30 or m_te.sum() < 30:
            continue
        if len(np.unique(y_all[m_te])) < 2:
            continue

        hgb = HistGradientBoostingClassifier(
            max_depth=4, max_leaf_nodes=18, min_samples_leaf=30,
            l2_regularization=4.0, learning_rate=0.03, max_iter=250, random_state=42,
        )
        hgb.fit(X_all.iloc[m_tr], y_all[m_tr])
        cal = TemporalCalibratedModel([hgb], method="sigmoid").fit_calibrator(X_all.iloc[m_va], y_all[m_va])
        p_te = cal.predict_proba(X_all.iloc[m_te])[:, 1]
        m = evaluate_predictions(y_all[m_te], p_te, float(y_all[m_tr].mean()))
        results.append({
            "test_year": int(ty),
            "train_n": int(m_tr.sum()),
            "test_n": int(m_te.sum()),
            "pos_rate": m["pos_rate"],
            "roc_auc": m["roc_auc"],
            "brier": m["brier"],
            "bss": m["brier_skill_vs_base"],
            "ece": m["ece"],
        })
    return results


def main() -> None:
    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
    RESEARCH_DIR.mkdir(parents=True, exist_ok=True)

    parquet_path = CACHE_DIR / "biotech_trials_processed.parquet"
    if parquet_path.exists():
        df = pd.read_parquet(parquet_path)
    else:
        df = build_datasets(force_refresh=False)["df_all"]

    eval_summary: dict[str, Any] = {
        "total_cached_trials": int(len(df)),
        "tasks": {},
    }

    # ------------------------------------------------------------------
    # TASK A: Trial Completion vs Failure (Phase 2 & 3, 2012-2023 start)
    # Strictly NO enrollment, NO num_locations, NO whyStopped!
    # ------------------------------------------------------------------
    df_a = df[
        df["target_trial_completion"].notna()
        & (df["start_date"] >= "2012-01-01")
        & (df["start_date"] <= "2023-12-31")
    ].copy()
    df_a["split"] = np.where(
        df_a["start_date"].dt.year <= 2019,
        "train",
        np.where(df_a["start_date"].dt.year == 2020, "val", "test"),
    )
    res_a = train_and_evaluate_task(
        "target_a_trial_completion",
        df_a,
        "target_trial_completion",
        "split",
        include_post_completion=False,
    )

    # Sensitivity check on Target A: Resolved-Date Split (Test = 2022-2025 completions/terminations)
    df_a_res = df[
        df["target_trial_completion"].notna()
        & (df["effective_end_date"] >= "2012-01-01")
        & (df["effective_end_date"] <= "2025-12-31")
        & (df["start_date"] >= "2010-01-01")
    ].copy()
    df_a_res["split"] = np.where(
        df_a_res["effective_end_date"].dt.year <= 2020,
        "train",
        np.where(df_a_res["effective_end_date"].dt.year == 2021, "val", "test"),
    )
    res_a_resdate = train_and_evaluate_task(
        "target_a_resolved_date_split",
        df_a_res,
        "target_trial_completion",
        "split",
        include_post_completion=False,
    )

    # Leakage Ablation Diagnostic on Target A: What happens if someone naively includes enrollment?
    res_a_leaky = train_and_evaluate_task(
        "target_a_LEAKY_WITH_ENROLLMENT_DIAGNOSTIC",
        df_a,
        "target_trial_completion",
        "split",
        include_post_completion=True,
    )

    # Expanding-window CV on Target A
    cv_a = run_expanding_window_cv(
        df_a, "target_trial_completion", "start_date",
        test_years=[2018, 2019, 2020, 2021, 2022, 2023],
        drug_disjoint=False,
    )

    # ------------------------------------------------------------------
    # TASK B1: Novel US CDER Phase 3 -> First FDA Approval within 5y
    # Excludes CBER modalities (vaccines, gene/cell therapies, blood factors)
    # not indexed in openFDA CDER drugsfda.json. Strictly drug-disjoint!
    # ------------------------------------------------------------------
    df_b_pool = df[
        df["phase"].isin(["PHASE3", "PHASE2_PHASE3"])
        & (~df["drug_already_approved_at_start"])
        & (~df["is_cber_modality"])
        & (df["has_us_site"] | (df["is_fda_regulated_drug"] == True))
    ].copy()
    df_b1 = assign_drug_disjoint_temporal_split(
        df_b_pool, "start_date", train_end_year=2018, val_end_year=2019, test_end_year=2021, min_year=2012,
    )
    res_b1 = train_and_evaluate_task(
        "target_b1_phase3_fda_approval_5y",
        df_b1,
        "target_fda_approval_5y_from_start",
        "split",
        include_post_completion=False,
        drop_cols=["is_vaccine", "drug_already_approved_at_start"],
    )
    cv_b1 = run_expanding_window_cv(
        df_b_pool[(df_b_pool["start_date"].dt.year >= 2012) & (df_b_pool["start_date"].dt.year <= 2021)],
        "target_fda_approval_5y_from_start",
        "start_date",
        test_years=[2017, 2018, 2019, 2020, 2021],
        drug_disjoint=True,
        drop_cols=["is_vaccine", "drug_already_approved_at_start"],
    )

    # ------------------------------------------------------------------
    # TASK B2: Unique Novel Drug Programs (1 row per drug at first pivotal P3)
    # ------------------------------------------------------------------
    df_b2_pool = df_b_pool.sort_values("start_date").drop_duplicates(subset=["drug_cluster_id"], keep="first")
    df_b2 = assign_drug_disjoint_temporal_split(
        df_b2_pool, "start_date", train_end_year=2018, val_end_year=2019, test_end_year=2021, min_year=2012,
    )
    res_b2 = train_and_evaluate_task(
        "target_b2_unique_drug_program_fda_5y",
        df_b2,
        "target_fda_approval_5y_from_start",
        "split",
        include_post_completion=False,
        drop_cols=["is_vaccine", "drug_already_approved_at_start"],
    )

    # ------------------------------------------------------------------
    # TASK B3: Post-Phase-3 Completion -> Pending FDA Approval within 3y
    # Completed novel US CDER P3 trials NOT YET approved at effective_end_date!
    # End dates 2012-2023 (Test = 2022-2023 completions, >=3y follow-up to Nov 2026)
    # Completed enrollment/locations ARE legitimately known pre-PDUFA!
    # ------------------------------------------------------------------
    df_b3_pool = df[
        df["phase"].isin(["PHASE3", "PHASE2_PHASE3"])
        & (df["overall_status"] == "COMPLETED")
        & (~df["drug_already_approved_at_end"])
        & (~df["is_cber_modality"])
        & (df["has_us_site"] | (df["is_fda_regulated_drug"] == True))
    ].copy()
    df_b3 = assign_drug_disjoint_temporal_split(
        df_b3_pool, "effective_end_date", train_end_year=2019, val_end_year=2021, test_end_year=2023, min_year=2012,
    )
    res_b3 = train_and_evaluate_task(
        "target_b3_completed_p3_pending_fda_3y",
        df_b3,
        "target_fda_approval_3y_from_end",
        "split",
        include_post_completion=True,
        drop_cols=["is_vaccine", "drug_already_approved_at_start"],
    )

    # ------------------------------------------------------------------
    # TASK C: Novel US Non-Vaccine Phase 2 -> Advance to Phase 3 or FDA within 4y
    # Strictly drug-cluster-disjoint! Train 2012-2018, Val 2019, Test 2020-2022
    # ------------------------------------------------------------------
    df_c_pool = df[
        (df["phase"] == "PHASE2")
        & (~df["drug_already_approved_at_start"])
        & (~df["had_prior_p3_before_start"])
        & (~df["is_vaccine"])
        & (df["has_us_site"] | (df["is_fda_regulated_drug"] == True))
    ].copy()
    df_c = assign_drug_disjoint_temporal_split(
        df_c_pool, "start_date", train_end_year=2018, val_end_year=2019, test_end_year=2022, min_year=2012,
    )
    res_c = train_and_evaluate_task(
        "target_c_phase2_advancement_4y",
        df_c,
        "target_p2_advance_4y",
        "split",
        include_post_completion=False,
        drop_cols=["is_vaccine", "drug_already_approved_at_start", "is_phase3", "is_phase2_phase3"],
    )
    cv_c = run_expanding_window_cv(
        df_c_pool[(df_c_pool["start_date"].dt.year >= 2012) & (df_c_pool["start_date"].dt.year <= 2022)],
        "target_p2_advance_4y",
        "start_date",
        test_years=[2018, 2019, 2020, 2021, 2022],
        drug_disjoint=True,
        drop_cols=["is_vaccine", "drug_already_approved_at_start", "is_phase3", "is_phase2_phase3"],
    )

    # ------------------------------------------------------------------
    # Persist trained champion artifacts + clean JSON evaluation report
    # ------------------------------------------------------------------
    model_bundles = {
        "trial_completion": (res_a, False),
        "phase3_fda_approval": (res_b1, False),
        "phase3_completed_fda": (res_b3, True),
        "phase2_advancement": (res_c, False),
    }

    metadata_out: dict[str, Any] = {"models": {}}
    for key, (res_dict, inc_post) in model_bundles.items():
        artifact_path = ARTIFACTS_DIR / f"{key}_model.joblib"
        bundle = {
            "task_name": res_dict["task_name"],
            "champion_name": res_dict["champion_name"],
            "model": res_dict["champion_model"],
            "feature_names": res_dict["feature_names"],
            "include_post_completion": inc_post,
            "global_base_rate_train": res_dict["global_base_rate_train"],
            "ta_base_rates_train": res_dict["ta_base_rates_train"],
            "cell_base_rates_train": res_dict["cell_base_rates_train"],
            "top_importances": res_dict["top_permutation_importances"],
        }
        joblib.dump(bundle, artifact_path)
        metadata_out["models"][key] = {
            "artifact_file": artifact_path.name,
            "champion_name": res_dict["champion_name"],
            "feature_count": len(res_dict["feature_names"]),
            "include_post_completion": inc_post,
            "global_base_rate_train": res_dict["global_base_rate_train"],
            "splits": res_dict["splits"],
            "champion_oos_metrics": res_dict["metrics_oos"].get(
                "blend_calibrated_sigmoid"
                if "blend" in res_dict["champion_name"]
                else ("hgb_calibrated_sigmoid" if "hgb" in res_dict["champion_name"] else "logreg_calibrated")
            ),
        }

    # Build a compact sponsor & drug historical snapshot for fast live inference
    sponsor_stats: dict[str, dict[str, Any]] = {}
    for sp, grp in df.groupby("sponsor_norm"):
        comp_cnt = int(((grp["overall_status"] == "COMPLETED") | (grp["stop_category"] == "STOPPED_EARLY_POSITIVE")).sum())
        res_cnt = int(len(grp))
        p3_cnt = int(grp["phase"].isin(["PHASE3", "PHASE2_PHASE3"]).sum())
        sponsor_stats[str(sp)] = {
            "p23_started": res_cnt,
            "p23_resolved": res_cnt,
            "p23_completed": comp_cnt,
            "completion_rate": round((comp_cnt + 5.0 * 0.72) / (res_cnt + 5.0), 4),
            "p3_resolved": p3_cnt,
        }
    (ARTIFACTS_DIR / "sponsor_history_index.json").write_text(json.dumps(sponsor_stats))
    (ARTIFACTS_DIR / "model_metadata.json").write_text(json.dumps(metadata_out, indent=2))

    # Strip non-serializable model objects before writing full eval JSON
    def _clean(r: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in r.items() if k not in ("champion_model", "logreg_model", "hgb_model")}

    eval_summary["tasks"] = {
        "target_a_trial_completion": _clean(res_a),
        "target_a_resolved_date_split": _clean(res_a_resdate),
        "target_a_leaky_enrollment_diagnostic": _clean(res_a_leaky),
        "target_b1_phase3_fda_approval_5y": _clean(res_b1),
        "target_b2_unique_drug_program_fda_5y": _clean(res_b2),
        "target_b3_completed_p3_pending_fda_3y": _clean(res_b3),
        "target_c_phase2_advancement_4y": _clean(res_c),
    }
    eval_summary["expanding_window_cv"] = {
        "target_a_trial_completion": cv_a,
        "target_b1_phase3_fda_approval_5y": cv_b1,
        "target_c_phase2_advancement_4y": cv_c,
    }

    eval_path = RESEARCH_DIR / "eval_results.json"
    eval_path.write_text(json.dumps(eval_summary, indent=2))
    print(f"\n[Done] Saved artifacts to {ARTIFACTS_DIR} and full evaluation to {eval_path}")


if __name__ == "__main__":
    main()
