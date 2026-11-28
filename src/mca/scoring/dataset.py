"""Assemble the training table: feature snapshot at decision offset + labels for that entry.

One row per (mint, offset). Only `complete` labels are used (window fully observed). Every token is
included (alerted, ignored and rejected) to avoid selection bias.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from mca.db.repo import Repo

NUMERIC_FEATURES = [
    "n_buys", "n_sells", "buy_sell_ratio", "volume_sol", "net_sol_flow", "trade_rate", "unique_buyers",
    "unique_sellers", "new_buyers_last_15s", "repeat_buyer_share", "price_change", "max_drawdown_so_far",
    "volatility", "curve_progress", "mcap_sol", "creator_initial_buy_pct", "creator_sells",
    "creator_sold_pct_of_bought", "creator_prior_launches", "creator_rug_rate", "top1_pct", "top5_pct",
    "top10_pct", "creator_pct", "holders", "insider_supply_pct", "sniper_count", "same_slot_buyers",
    "bundler_share", "round_trip_wallets", "volume_per_wallet_sol", "smart_wallet_count",
    "smart_wallet_buy_share", "hour_utc", "dow", "launch_rate_1h", "graduation_rate_1h", "rugcheck_score",
    "rugcheck_danger", "duplicate_names", "sol_estimated_share", "offset_s",
]
KNN_FEATURES = ["unique_buyers", "buy_sell_ratio", "net_sol_flow", "trade_rate", "price_change",
                "curve_progress", "top10_pct", "insider_supply_pct", "creator_pct", "offset_s"]


def _flatten_label(lab: dict[str, Any], tp_sl_key: str) -> dict[str, Any]:
    h = lab["horizon_min"]
    out = {f"max_return_{h}m": lab["max_return"], f"max_drawdown_{h}m": lab["max_drawdown"],
           f"final_return_{h}m": lab["final_return"], f"rugged_{h}m": float(lab["rugged"]),
           f"complete_{h}m": bool(lab["complete"])}
    tps = (lab.get("tp_sl") or {}).get(tp_sl_key)
    out[f"tp_before_sl_{h}m"] = np.nan if tps is None else float(tps)
    return out


async def build_dataset(repo: Repo, tp_sl_key: str = "0.30/0.20") -> pd.DataFrame:
    """Return one row per (mint, decision offset) with features + label columns. Sorted by entry time."""
    feats = await repo.all_features()
    labels = await repo.all_labels()
    lab_idx: dict[tuple[str, str], dict[str, Any]] = {}
    for lab in labels:
        key = (lab["mint"], lab["entry_kind"])
        lab_idx.setdefault(key, {"entry_ts": lab["entry_ts"], "entry_price": lab["entry_price"]})
        lab_idx[key].update(_flatten_label(lab, tp_sl_key))
    dec_idx: dict[tuple[str, int], dict[str, Any]] = {}
    rejected_at: dict[str, int] = {}
    for d in await repo.all_decisions():
        dec_idx[(d["mint"], d["offset_s"])] = d
        if d["gates_passed"] is False or (d["opportunity"] is None and d["suppressed_reason"] == "rejected"):
            rejected_at[d["mint"]] = min(rejected_at.get(d["mint"], 10**9), d["offset_s"])
    rows = []
    for fr in feats:
        key = (fr["mint"], f"snap{fr['offset_s']}")
        if key not in lab_idx:
            continue
        f = fr["features"] or {}
        row: dict[str, Any] = {"mint": fr["mint"], "offset_s": fr["offset_s"], "ts": fr["ts"]}
        for k in NUMERIC_FEATURES:
            v = f.get(k)
            row[k] = float(v) if isinstance(v, int | float) and not isinstance(v, bool) else np.nan
        row["data_complete"] = bool(f.get("data_complete"))
        dec = dec_idx.get((fr["mint"], fr["offset_s"]))
        rej = rejected_at.get(fr["mint"])
        row["gates_passed"] = not (rej is not None and fr["offset_s"] >= rej)
        row["rules_opportunity"] = dec["opportunity"] if dec and dec["opportunity"] is not None else np.nan
        row["rules_should_alert"] = bool(dec["should_alert"]) if dec else False
        row.update(lab_idx[key])
        rows.append(row)
    df = pd.DataFrame(rows)
    if not df.empty:
        df = df.sort_values(["ts", "mint", "offset_s"], kind="mergesort").reset_index(drop=True)
    return df
