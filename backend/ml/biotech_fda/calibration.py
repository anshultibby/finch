"""Pickle-safe temporal post-hoc calibration wrapper compatible with scikit-learn."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
from scipy.special import logit
from sklearn.base import BaseEstimator, ClassifierMixin
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression


class TemporalCalibratedModel(BaseEstimator, ClassifierMixin):
    """
    Wraps one or more pre-fitted probabilistic classifiers with post-hoc Platt
    sigmoid or Isotonic calibration fit strictly on a held-out temporal
    validation split.
    """

    def __init__(
        self,
        base_models: list[Any],
        weights: list[float] | None = None,
        method: str = "sigmoid",
        feature_names: list[str] | None = None,
    ):
        self.base_models = base_models
        self.weights = weights if weights is not None else [1.0 / len(base_models)] * len(base_models)
        self.method = method  # "none", "sigmoid", "isotonic"
        self.feature_names = feature_names or []
        self.calibrator: Any = None
        self.classes_ = np.array([0, 1])

    def _raw_proba(self, X: pd.DataFrame) -> np.ndarray:
        probs = np.zeros(len(X), dtype=np.float64)
        for m, w in zip(self.base_models, self.weights):
            probs += w * m.predict_proba(X)[:, 1]
        return np.clip(probs, 1e-6, 1.0 - 1e-6)

    def fit(self, X_val: pd.DataFrame, y_val: np.ndarray) -> "TemporalCalibratedModel":
        return self.fit_calibrator(X_val, y_val)

    def fit_calibrator(self, X_val: pd.DataFrame, y_val: np.ndarray) -> "TemporalCalibratedModel":
        self.classes_ = np.array([0, 1])
        raw = self._raw_proba(X_val)
        if self.method == "sigmoid":
            lr = LogisticRegression(C=10.0, solver="lbfgs")
            lr.fit(logit(raw).reshape(-1, 1), y_val)
            self.calibrator = lr
        elif self.method == "isotonic":
            iso = IsotonicRegression(y_min=0.01, y_max=0.99, out_of_bounds="clip")
            iso.fit(raw, y_val)
            self.calibrator = iso
        else:
            self.calibrator = None
        return self

    def predict_proba(self, X: pd.DataFrame) -> np.ndarray:
        raw = self._raw_proba(X)
        if self.method == "sigmoid" and self.calibrator is not None:
            p = self.calibrator.predict_proba(logit(raw).reshape(-1, 1))[:, 1]
        elif self.method == "isotonic" and self.calibrator is not None:
            p = self.calibrator.predict(raw)
        else:
            p = raw
        p = np.clip(p, 0.005, 0.995)
        return np.column_stack([1.0 - p, p])

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        return (self.predict_proba(X)[:, 1] >= 0.5).astype(int)
