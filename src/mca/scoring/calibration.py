"""Calibration utilities: isotonic calibrator, ECE, reliability curve, quantile coverage, pinball loss."""

from __future__ import annotations

from typing import Any

import numpy as np
from sklearn.isotonic import IsotonicRegression


def ece(p: np.ndarray, y: np.ndarray, bins: int = 10) -> float:
    """Expected calibration error with equal-width bins."""
    p, y = np.asarray(p, float), np.asarray(y, float)
    if len(p) == 0:
        return float("nan")
    edges = np.linspace(0, 1, bins + 1)
    idx = np.clip(np.digitize(p, edges[1:-1]), 0, bins - 1)
    err = 0.0
    for b in range(bins):
        m = idx == b
        if m.any():
            err += m.mean() * abs(p[m].mean() - y[m].mean())
    return float(err)


def reliability_curve(p: np.ndarray, y: np.ndarray, bins: int = 10) -> list[dict[str, float]]:
    p, y = np.asarray(p, float), np.asarray(y, float)
    edges = np.linspace(0, 1, bins + 1)
    idx = np.clip(np.digitize(p, edges[1:-1]), 0, bins - 1)
    return [{"bin": float(edges[b]), "n": float((idx == b).sum()), "pred": float(p[idx == b].mean()),
             "obs": float(y[idx == b].mean())} for b in range(bins) if (idx == b).any()]


def coverage(y: np.ndarray, q_pred: np.ndarray) -> float:
    """Share of outcomes at or below the predicted quantile (should be ~q)."""
    return float(np.mean(np.asarray(y) <= np.asarray(q_pred))) if len(y) else float("nan")


def pinball(y: np.ndarray, q_pred: np.ndarray, q: float) -> float:
    d = np.asarray(y) - np.asarray(q_pred)
    return float(np.mean(np.maximum(q * d, (q - 1) * d))) if len(d) else float("nan")


class IsotonicCalibrator:
    """Monotone mapping raw score -> calibrated probability."""

    def __init__(self) -> None:
        self.iso = IsotonicRegression(out_of_bounds="clip", y_min=0.0, y_max=1.0)
        self.fitted = False

    def fit(self, p: Any, y: Any) -> IsotonicCalibrator:
        if len(np.unique(y)) > 1 and len(p) >= 20:
            self.iso.fit(p, y)
            self.fitted = True
        return self

    def transform(self, p: Any) -> np.ndarray:
        return np.asarray(self.iso.predict(p) if self.fitted else p, float)
