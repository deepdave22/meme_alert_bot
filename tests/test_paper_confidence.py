"""Paper-trade simulator, costs and confidence logic."""

from __future__ import annotations

from conftest import T0, trade

from mca.config import AppConfig, ConfidenceCfg
from mca.models import Confidence
from mca.paper.costs import india_after_tax, net_return
from mca.paper.simulator import simulate
from mca.scoring.confidence import Evidence, compute_confidence

M = "M"


def path(prices: list[tuple[float, float]]) -> list:  # type: ignore[type-arg]
    return [trade(M, T0 + t, f"w{i}", True, 1, 1, p) for i, (t, p) in enumerate(prices)]


def test_costs_make_flat_trade_negative(cfg: AppConfig) -> None:
    r = net_return(cfg.paper, 1.0, 1.0, 30, 30)
    assert r["gross_return"] == 0 and r["net_return"] < -0.03  # 2x1.25% fee + slippage + impact + priority


def test_simulate_tp_sl_time(cfg: AppConfig) -> None:
    p = cfg.paper
    tp_path = path([(0, 1.0), (5, 1.0), (20, 1.1), (40, 1.4)])
    r = simulate(p, tp_path, T0, data_end_ts=T0 + 3600)
    assert r["status"] == "CLOSED" and r["exit_reason"] == "TP" and r["entry_ts"] == T0 + p.entry_delay_s
    assert r["gross_return"] >= p.take_profit and r["net_return"] < r["gross_return"]
    sl = simulate(p, path([(0, 1.0), (30, 0.7)]), T0, data_end_ts=T0 + 3600)
    assert sl["exit_reason"] == "SL" and sl["net_return"] < -p.stop_loss
    tm = simulate(p, path([(0, 1.0), (30, 1.05)]), T0, data_end_ts=T0 + 3600)
    assert tm["exit_reason"] == "TIME"
    still_open = simulate(p, path([(0, 1.0), (30, 1.05)]), T0, data_end_ts=T0 + 60)
    assert still_open["status"] == "OPEN"


def test_india_after_tax_no_loss_setoff() -> None:
    r = india_after_tax([1.0, -1.0], gross_sells_sol=[2.0, 0.5])
    assert r["pre_tax_sol"] == 0 and r["tax_sol"] == 0.3 and r["after_tax_sol"] == -0.3


def test_confidence_levels() -> None:
    c = ConfidenceCfg()
    rules = Evidence("RULES", False, None, 500, True, 50000)
    assert compute_confidence(rules, c)[0] == Confidence.LOW
    ml_unval = Evidence("ML", False, 0.01, 500, True, 50000, validation_reason="CI<=0")
    assert compute_confidence(ml_unval, c) == (Confidence.LOW, "model not validated (CI<=0)")
    few = Evidence("ML", True, 0.01, 50, True, 50000)
    assert compute_confidence(few, c)[0] == Confidence.LOW
    med = Evidence("ML", True, 0.01, 500, True, 50000, bucket={"n": 100, "mean_net": 0.05, "ci_low": 0.01})
    assert compute_confidence(med, c)[0] == Confidence.MEDIUM
    high = Evidence("ML", True, 0.01, 500, True, 50000, bucket={"n": 400, "mean_net": 0.05, "ci_low": 0.01})
    lvl, why = compute_confidence(high, c)
    assert lvl == Confidence.HIGH and "CI low" in why
    bad_cal = Evidence("ML", True, 0.2, 500, True, 50000)
    assert compute_confidence(bad_cal, c)[0] == Confidence.LOW
    missing = Evidence("ML", True, 0.01, 500, False, 50000)
    assert compute_confidence(missing, c) == (Confidence.LOW, "key features missing")


def test_knn_pool_guard_hides_ranges_when_pool_is_everyone(cfg: AppConfig) -> None:
    """Real bug (2026-11-28): pool of 124 with k=200 returned every token for every query => identical ranges."""
    import numpy as np
    import pandas as pd

    from mca.scoring.dataset import KNN_FEATURES
    from mca.scoring.knn import KnnIndex

    rng = np.random.default_rng(0)
    n = 124
    df = pd.DataFrame({c: rng.normal(size=n) for c in KNN_FEATURES})
    df["mint"] = [f"m{i}" for i in range(n)]
    df["entry_ts"] = 0.0
    for col, v in (("max_return_15m", rng.uniform(0, 2, n)), ("max_drawdown_15m", -rng.uniform(0, 1, n)),
                   ("final_return_15m", rng.normal(size=n)), ("rugged_15m", rng.integers(0, 2, n)),
                   ("complete_15m", np.ones(n, bool))):
        df[col] = v
    nb = KnnIndex(df).query({}, 200, 10_000.0, cfg.paper)
    assert nb.count == n and nb.pool == n
    assert nb.pool < cfg.model.knn_min_pool_factor * cfg.model.knn_neighbors  # => scorer shows n/a
