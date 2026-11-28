"""Confidence is a function of evidence, never a vibe (spec section 7).

LOW    rules mode, OR model not validated, OR < min_neighbors similar launches, OR key features missing.
MEDIUM model validated, ECE <= max_ece, >= min_neighbors, complete data.
HIGH   MEDIUM + the score bucket's walk-forward net PnL is positive with bootstrap lower bound > 0 over
       >= min_bucket_samples alerts.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from mca.config import ConfidenceCfg
from mca.models import Confidence


@dataclass
class Evidence:
    mode: str  # RULES | ML
    model_validated: bool
    ece: float | None
    n_neighbors: int
    data_complete: bool
    total_labeled: int
    bucket: dict[str, Any] | None = None  # {"n": int, "mean_net": float, "ci_low": float}
    validation_reason: str = ""


def compute_confidence(ev: Evidence, cfg: ConfidenceCfg) -> tuple[Confidence, str]:
    """Return (level, one-line reason)."""
    if ev.mode == "RULES":
        why = f"rules mode; ML not validated ({ev.validation_reason or 'no validated model'})"
        if ev.n_neighbors < cfg.min_neighbors:
            why += f"; {ev.n_neighbors}<{cfg.min_neighbors} similar launches"
        return Confidence.LOW, why
    if not ev.model_validated:
        return Confidence.LOW, f"model not validated ({ev.validation_reason})"
    if ev.total_labeled < cfg.min_total_labeled_tokens:
        return Confidence.LOW, f"only {ev.total_labeled}<{cfg.min_total_labeled_tokens} labeled tokens"
    if ev.n_neighbors < cfg.min_neighbors:
        return Confidence.LOW, f"only {ev.n_neighbors}<{cfg.min_neighbors} similar launches"
    if not ev.data_complete:
        return Confidence.LOW, "key features missing"
    if ev.ece is None or ev.ece > cfg.max_ece:
        return Confidence.LOW, f"calibration ECE {ev.ece} > {cfg.max_ece}"
    b = ev.bucket
    if b and b.get("n", 0) >= cfg.min_bucket_samples and b.get("mean_net", 0) > 0 and b.get("ci_low", 0) > 0:
        return Confidence.HIGH, (f"validated; score bucket net {b['mean_net']:+.1%} "
                                 f"(CI low {b['ci_low']:+.1%}, n={b['n']})")
    n = b.get("n", 0) if b else 0
    return Confidence.MEDIUM, f"validated, calibrated, {ev.n_neighbors} similar; bucket evidence insufficient (n={n})"
