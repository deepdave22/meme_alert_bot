"""Features, leakage (features at T must not change when future trades are added) and labels."""

from __future__ import annotations

from conftest import CREATOR, T0, created, record_with, trade

from mca.config import AppConfig
from mca.features.builder import build_features
from mca.scoring.labels import label_entry, price_at

MINT = "MintA111111111111111111111111111111111111pump"


def base_trades() -> list:  # type: ignore[type-arg]
    ts = [trade(MINT, T0 + 0.5, CREATOR, True, 0.5, 15e6, 3.0e-8, slot=100)]
    for i in range(10):
        ts.append(trade(MINT, T0 + 2 + i * 2, f"B{i}", True, 0.4, 10e6, 3.0e-8 * (1 + 0.02 * i), slot=110 + i))
    ts.append(trade(MINT, T0 + 25, "B1", False, 0.2, 5e6, 3.3e-8, slot=140))
    return ts


def test_leakage_future_trades_do_not_change_features(cfg: AppConfig) -> None:
    """LEAKAGE TEST: features at T+30 are identical with or without trades after T+30."""
    past = base_trades()
    rec_a = record_with(past, created(MINT))
    fa, _ = build_features(rec_a, 30, cfg, set(), {})
    future = [trade(MINT, T0 + 31 + i, f"F{i}", i % 2 == 0, 5, 100e6, 9e-8, slot=200 + i) for i in range(30)]
    rec_b = record_with(past + future, created(MINT))
    fb, _ = build_features(rec_b, 30, cfg, set(), {})
    assert fa == fb


def test_leakage_network_features_respect_fetch_time(cfg: AppConfig) -> None:
    rec = record_with(base_trades(), created(MINT))
    rec.extra["gates_ts"] = T0 + 60
    rec.extra["rugcheck"] = {"score_normalised": 10, "danger_count": 0}
    f30, missing = build_features(rec, 30, cfg, set(), {})
    assert f30["rugcheck_score"] is None and "rugcheck_score" in missing
    f60, _ = build_features(rec, 60, cfg, set(), {})
    assert f60["rugcheck_score"] == 10


def test_feature_values(cfg: AppConfig) -> None:
    rec = record_with(base_trades(), created(MINT))
    f, _ = build_features(rec, 30, cfg, {"B3"}, {"launch_rate_1h": 1000.0, "graduation_rate_1h": 0.01})
    assert f["n_buys"] == 11 and f["n_sells"] == 1 and f["unique_buyers"] == 11
    assert abs(f["net_sol_flow"] - (0.5 + 4.0 - 0.2)) < 1e-9
    assert f["smart_wallet_count"] == 1
    assert f["creator_initial_buy_pct"] > 0 and f["creator_sells"] == 0
    assert f["price_change"] > 0 and f["data_complete"] is True


def test_labels_relative_to_entry_price(cfg: AppConfig) -> None:
    ts = [trade(MINT, T0 + 10, "a", True, 1, 1, 1.0), trade(MINT, T0 + 60, "b", True, 1, 1, 2.0),
          trade(MINT, T0 + 120, "c", True, 1, 1, 1.5), trade(MINT, T0 + 200, "d", False, 1, 1, 0.9)]
    lab = label_entry(ts, T0 + 30, 5, cfg.labels, set(), data_end_ts=T0 + 1000)
    assert lab is not None
    assert lab["entry_price"] == 1.0  # price at entry time, not launch
    assert abs(lab["max_return"] - 1.0) < 1e-12 and abs(lab["max_drawdown"] + 0.1) < 1e-12
    assert lab["tp_sl"]["0.30/0.20"] == 1 and lab["complete"] is True
    assert lab["rugged"] is False


def test_rug_label_from_peak_and_incomplete(cfg: AppConfig) -> None:
    ts = [trade(MINT, T0 + 10, "a", True, 1, 1, 1.0), trade(MINT, T0 + 40, "b", True, 1, 1, 3.0),
          trade(MINT, T0 + 80, "c", False, 1, 1, 0.5)]
    lab = label_entry(ts, T0 + 30, 15, cfg.labels, set(), data_end_ts=T0 + 100)
    assert lab and lab["rugged"] is True and lab["complete"] is False
    assert price_at(ts, T0 + 39.9) == 1.0
