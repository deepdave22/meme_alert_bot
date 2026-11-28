"""Walk-forward validation with embargo, metrics, baselines and the validation gate.

Splits: rows sorted by time into (folds+1) consecutive chunks; fold i trains on chunks[0..i] and tests on
chunk i+1. Training rows whose label window overlaps the test start (ts > test_start - embargo) are
dropped (embargo = label horizon). Never random-split.

Policies (one alert per mint: the first decision offset where the policy fires):
- baseline_all_gated: every gate-passed token at its first decision offset.
- baseline_rules_v0: the rules v0 `should_alert` decision.
- ml: p_rug <= 0.5 and model-expected net > 0 (from calibrated P(TP before SL) or quantiles).
Realized net per alert = TP if tp_before_sl==1, -SL if 0, else clipped final return; minus round-trip costs.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
from sklearn.metrics import average_precision_score, roc_auc_score

from mca.config import AppConfig
from mca.scoring.calibration import coverage, ece, pinball, reliability_curve
from mca.scoring.knn import round_trip_cost_pct
from mca.scoring.model import H, ModelBundle


def realized_net(df: pd.DataFrame, cfg: AppConfig) -> np.ndarray:
    tp, sl = cfg.paper.take_profit, cfg.paper.stop_loss
    t = df[f"tp_before_sl_{H}m"].to_numpy(float)
    fin = df[f"final_return_{H}m"].to_numpy(float)
    gross = np.where(np.isnan(t), np.clip(fin, -sl, tp), np.where(t == 1, tp, -sl))
    return np.asarray(gross - round_trip_cost_pct(cfg.paper), float)


def bootstrap_ci(x: np.ndarray, n: int, seed: int, alpha: float = 0.05) -> tuple[float, float]:
    if len(x) == 0:
        return float("nan"), float("nan")
    rng = np.random.default_rng(seed)
    means = rng.choice(x, size=(n, len(x)), replace=True).mean(axis=1)
    return float(np.quantile(means, alpha / 2)), float(np.quantile(means, 1 - alpha / 2))


def first_fire(df: pd.DataFrame, fire: np.ndarray) -> pd.DataFrame:
    """Keep, per mint, the earliest-offset row where `fire` is True."""
    d = df.assign(_fire=fire)
    d = d[d["_fire"]].sort_values(["mint", "offset_s"], kind="mergesort")
    return d.groupby("mint", sort=False).head(1)


def ml_fire(pred: pd.DataFrame, cfg: AppConfig) -> np.ndarray:
    tp, sl = cfg.paper.take_profit, cfg.paper.stop_loss
    cost = round_trip_cost_pct(cfg.paper)
    p_tp = pred["p_tp"].to_numpy(float)
    exp = np.where(np.isnan(p_tp), np.minimum(pred["max_return_q50"].to_numpy(float), tp)
                   + np.maximum(pred["max_drawdown_q50"].to_numpy(float), -sl), p_tp * tp - (1 - p_tp) * sl) - cost
    p_rug = np.nan_to_num(pred["p_rug"].to_numpy(float), nan=1.0)
    return np.asarray((p_rug <= 0.5) & (exp > 0), bool)


def policy_stats(sel: pd.DataFrame, cfg: AppConfig, seed: int) -> dict[str, Any]:
    nets = realized_net(sel, cfg) if len(sel) else np.array([])
    lo, hi = bootstrap_ci(nets, cfg.model.bootstrap_samples, seed)
    return {"n": int(len(nets)), "mean_net": float(nets.mean()) if len(nets) else float("nan"),
            "ci_low": lo, "ci_high": hi}


def walk_forward(df: pd.DataFrame, cfg: AppConfig) -> dict[str, Any]:
    """Run walk-forward validation. Returns metrics per fold and pooled out-of-sample results."""
    df = df[df[f"complete_{H}m"].astype(bool)].sort_values("ts", kind="mergesort").reset_index(drop=True)
    folds = cfg.model.walk_forward_folds
    chunks = np.array_split(np.arange(len(df)), folds + 1)
    emb = cfg.model.embargo_minutes * 60
    seed = cfg.model.seed
    fold_out: list[dict[str, Any]] = []
    oos: list[pd.DataFrame] = []
    for i in range(folds):
        tr_idx = np.concatenate(chunks[: i + 1])
        te_idx = chunks[i + 1]
        if len(te_idx) == 0 or len(tr_idx) < 50:
            continue
        test = df.iloc[te_idx]
        train = df.iloc[tr_idx]
        train = train[train["ts"] <= test["ts"].min() - emb]
        if len(train) < 50:
            continue
        model = ModelBundle(cfg.model.quantiles, seed).fit(train)
        pred = model.predict_frame(test)
        tq = pd.concat([test, pred], axis=1)
        tq["_fold"] = i
        oos.append(tq)
        m: dict[str, Any] = {"fold": i, "train_n": int(len(train)), "test_n": int(len(test)),
                             "test_from": float(test["ts"].min()), "test_to": float(test["ts"].max())}
        for name, col in (("max_return", f"max_return_{H}m"), ("max_drawdown", f"max_drawdown_{H}m")):
            for q in cfg.model.quantiles:
                c = f"{name}_q{int(q * 100)}"
                m[f"pinball_{c}"] = pinball(test[col].to_numpy(float), pred[c].to_numpy(float), q)
                m[f"coverage_{c}"] = coverage(test[col].to_numpy(float), pred[c].to_numpy(float))
        y = test[f"rugged_{H}m"].to_numpy(float)
        pr = pred["p_rug"].to_numpy(float)
        if len(np.unique(y)) > 1 and not np.isnan(pr).all():
            m["rug_auc"], m["rug_pr_auc"] = float(roc_auc_score(y, pr)), float(average_precision_score(y, pr))
        m["rug_ece"] = ece(np.nan_to_num(pr, nan=0.5), y)
        k = max(1, len(test) // 20)
        top = test.assign(_s=-pr).nsmallest(k, "_s") if not np.isnan(pr).all() else test.iloc[0:0]
        m["precision_at_top5pct_not_rug"] = float(1 - top[f"rugged_{H}m"].mean()) if len(top) else None
        for pol, fire in (("ml", ml_fire(pred, cfg)), ("baseline_all_gated", test["gates_passed"].to_numpy(bool)),
                          ("baseline_rules_v0", test["rules_should_alert"].to_numpy(bool))):
            m[f"pnl_{pol}"] = policy_stats(first_fire(test, fire), cfg, seed + i)
        fold_out.append(m)
    if not oos:
        return {"folds": [], "pooled": {}, "n_rows": int(len(df))}
    allp = pd.concat(oos)
    pooled: dict[str, Any] = {"n_oos": int(len(allp))}
    y = allp[f"rugged_{H}m"].to_numpy(float)
    pr = np.nan_to_num(allp["p_rug"].to_numpy(float), nan=0.5)
    pooled["rug_ece"] = ece(pr, y)
    pooled["rug_reliability"] = reliability_curve(pr, y)
    for q in cfg.model.quantiles:
        c = f"max_return_q{int(q * 100)}"
        pooled[f"coverage_{c}"] = coverage(allp[f"max_return_{H}m"].to_numpy(float), allp[c].to_numpy(float))
    for pol, fire in (("ml", ml_fire(allp, cfg)), ("baseline_all_gated", allp["gates_passed"].to_numpy(bool)),
                      ("baseline_rules_v0", allp["rules_should_alert"].to_numpy(bool))):
        pooled[f"pnl_{pol}"] = policy_stats(first_fire(allp, fire), cfg, seed)
    # score buckets (rules opportunity) for HIGH confidence evidence
    buckets: dict[str, Any] = {}
    sel = first_fire(allp, ml_fire(allp, cfg))
    if len(sel):
        b = (sel["rules_opportunity"].fillna(0) // 20 * 20).astype(int)
        for key, g in sel.groupby(b):
            buckets[str(int(key))] = policy_stats(g, cfg, seed)
    pooled["score_buckets"] = buckets
    return {"folds": fold_out, "pooled": pooled, "n_rows": int(len(df))}


def validation_gate(res: dict[str, Any], n_tokens: int, cfg: AppConfig) -> tuple[bool, str]:
    """ML alerts are allowed only if every condition holds. Returns (validated, reason)."""
    c = cfg.confidence
    fails: list[str] = []
    if n_tokens < c.min_total_labeled_tokens:
        fails.append(f"{n_tokens}<{c.min_total_labeled_tokens} labeled tokens")
    p = res.get("pooled") or {}
    if not p:
        fails.append("no walk-forward folds (too little data)")
        return False, "; ".join(fails)
    ml, b1, b2 = p["pnl_ml"], p["pnl_baseline_all_gated"], p["pnl_baseline_rules_v0"]
    if not (ml["n"] and ml["mean_net"] > np.nan_to_num(b1["mean_net"], nan=-1e9)
            and ml["mean_net"] > np.nan_to_num(b2["mean_net"], nan=-1e9)):
        fails.append(f"ML net {ml['mean_net']:+.3f} does not beat baselines "
                     f"(all-gated {b1['mean_net']:+.3f}, rules {b2['mean_net']:+.3f})")
    if not (ml["n"] and ml["ci_low"] > 0):
        fails.append(f"ML net CI lower bound {ml['ci_low']:+.3f} <= 0")
    if not (p["rug_ece"] <= c.max_ece):
        fails.append(f"rug ECE {p['rug_ece']:.3f} > {c.max_ece}")
    cov90 = p.get("coverage_max_return_q90", float("nan"))
    if not (0.85 <= cov90 <= 0.95):
        fails.append(f"P90 coverage {cov90:.2f} outside [0.85,0.95]")
    return (not fails), ("passed" if not fails else "; ".join(fails))
