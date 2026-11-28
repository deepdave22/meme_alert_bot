"""Walk-forward validation, quantile models and the validation gate on synthetic data."""

from __future__ import annotations

import numpy as np
import pandas as pd

from mca.config import AppConfig
from mca.scoring.dataset import NUMERIC_FEATURES
from mca.scoring.knn import KnnIndex
from mca.scoring.model import ModelBundle
from mca.scoring.validate import bootstrap_ci, validation_gate, walk_forward


def synthetic(n: int = 1200, seed: int = 0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    df = pd.DataFrame({k: rng.normal(size=n) for k in NUMERIC_FEATURES})
    df["unique_buyers"] = rng.integers(1, 80, n).astype(float)
    df["insider_supply_pct"] = rng.uniform(0, 60, n)
    df["offset_s"] = 30.0
    df["mint"] = [f"m{i}" for i in range(n)]
    df["ts"] = 1.8e9 + np.arange(n) * 60.0
    df["entry_ts"] = df["ts"]
    signal = df["unique_buyers"] / 80 - df["insider_supply_pct"] / 60
    df["max_return_15m"] = np.exp(rng.normal(signal, 0.5)) - 0.9
    df["max_drawdown_15m"] = -np.clip(rng.beta(2, 3, n) - signal * 0.1, 0, 1)
    df["final_return_15m"] = df["max_return_15m"] * 0.3 + df["max_drawdown_15m"] * 0.5
    df["rugged_15m"] = (rng.uniform(size=n) < 1 / (1 + np.exp(3 * signal))).astype(float)
    df["tp_before_sl_15m"] = (df["max_return_15m"] > 0.3).astype(float)
    df["complete_15m"] = True
    df["gates_passed"] = True
    df["rules_should_alert"] = df["unique_buyers"] > 40
    df["rules_opportunity"] = df["unique_buyers"]
    return df


def test_model_quantiles_are_ordered_and_reproducible(cfg: AppConfig) -> None:
    df = synthetic(600)
    m1 = ModelBundle(cfg.model.quantiles, 7).fit(df)
    m2 = ModelBundle(cfg.model.quantiles, 7).fit(df)
    p1, p2 = m1.predict_frame(df.head(50)), m2.predict_frame(df.head(50))
    pd.testing.assert_frame_equal(p1, p2)  # reproducible via seed
    assert (p1["max_return_q10"] <= p1["max_return_q50"]).all() and (p1["max_return_q50"] <= p1["max_return_q90"]).all()
    one = m1.predict({k: 1.0 for k in NUMERIC_FEATURES})
    assert 0 <= one["p_rug"] <= 1


def test_walk_forward_and_gate(cfg: AppConfig) -> None:
    cfg.model.bootstrap_samples = 200
    res = walk_forward(synthetic(), cfg)
    assert len(res["folds"]) >= 3
    for f in res["folds"]:
        assert f["test_from"] > 0 and f["train_n"] > 0
        assert {"pnl_ml", "pnl_baseline_all_gated", "pnl_baseline_rules_v0"} <= f.keys()
    ok, reason = validation_gate(res, n_tokens=1200, cfg=cfg)
    assert ok is False and "labeled tokens" in reason  # far below min_total_labeled_tokens=20000


def test_walk_forward_embargo_excludes_overlap(cfg: AppConfig) -> None:
    cfg.model.embargo_minutes = 600  # huge embargo removes most training rows
    res = walk_forward(synthetic(400), cfg)
    for f in res["folds"]:
        assert f["train_n"] < 400


def test_bootstrap_ci() -> None:
    lo, hi = bootstrap_ci(np.array([0.1] * 50 + [-0.1] * 50), 500, 0)
    assert lo < 0 < hi


def test_knn_no_leakage(cfg: AppConfig) -> None:
    df = synthetic(300)
    idx = KnnIndex(df)
    early = idx.query({"unique_buyers": 40}, 50, now_ts=df["ts"].iloc[10] + 15 * 60, paper=cfg.paper)
    assert early.count <= 11  # only labels whose window ended before now
    late = idx.query({"unique_buyers": 40}, 50, now_ts=1e12, paper=cfg.paper)
    assert late.count == 50 and late.up_p10 is not None and late.up_p10 <= (late.up_p90 or 0)
