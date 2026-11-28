"""Feature snapshots at T+15/30/60/120s after creation. See docs/FEATURES.md for definitions.

LEAKAGE RULE: every feature uses only trades with ts <= snapshot_ts (enforced by `_trades_upto`
and covered by tests/test_leakage.py). Network-derived features (RugCheck/metadata/authority) are only
included if they were fetched at or before snapshot_ts.
"""

from __future__ import annotations

import math
import time as _time
from typing import Any

from mca.config import AppConfig
from mca.ingest import pump_decoder as pd
from mca.models import Trade
from mca.safety.clusters import cluster_stats
from mca.safety.gates import holder_stats, wash_stats
from mca.tracking.token_tracker import TokenRecord

# Features the scorer needs; if any is missing the data is "incomplete" (confidence capped at LOW).
KEY_FEATURES = ["unique_buyers", "buy_sell_ratio", "net_sol_flow", "price_change", "top10_pct",
                "insider_supply_pct", "creator_pct"]


def _trades_upto(rec: TokenRecord, ts: float) -> list[Trade]:
    out = []
    for t in rec.trades:
        if t.ts > ts:
            break
        out.append(t)
    return out


def build_features(rec: TokenRecord, offset_s: int, cfg: AppConfig, smart_wallets: set[str],
                   regime: dict[str, float]) -> tuple[dict[str, Any], list[str]]:
    """Return (features, missing_feature_names) for the snapshot at created_ts + offset_s."""
    ts = rec.created_ts + offset_s
    trades = _trades_upto(rec, ts)
    buys = [t for t in trades if t.is_buy]
    sells = [t for t in trades if not t.is_buy]
    f: dict[str, Any] = {"offset_s": offset_s}
    missing: list[str] = []

    f["n_buys"], f["n_sells"], f["n_trades"] = len(buys), len(sells), len(trades)
    f["buy_sell_ratio"] = len(buys) / max(len(sells), 1)
    f["volume_sol"] = sum(t.sol_amount for t in trades)
    f["net_sol_flow"] = sum(t.sol_amount for t in buys) - sum(t.sol_amount for t in sells)
    f["trade_rate"] = len(trades) / max(offset_s, 1)
    f["sol_estimated_share"] = (sum(t.sol_estimated for t in trades) / len(trades)) if trades else 0.0

    buyers = {t.trader for t in buys}
    f["unique_buyers"], f["unique_sellers"] = len(buyers), len({t.trader for t in sells})
    window = min(15, offset_s)
    early = {t.trader for t in buys if t.ts <= ts - window}
    f["new_buyers_last_15s"] = len(buyers - early)
    counts: dict[str, int] = {}
    for t in buys:
        counts[t.trader] = counts.get(t.trader, 0) + 1
    f["repeat_buyer_share"] = (sum(1 for c in counts.values() if c > 1) / len(counts)) if counts else 0.0

    prices = [t.price_sol for t in trades if t.price_sol > 0]
    if prices:
        f["price_sol"] = prices[-1]
        f["price_change"] = prices[-1] / prices[0] - 1
        peak, mdd = prices[0], 0.0
        for p in prices:
            peak = max(peak, p)
            mdd = min(mdd, p / peak - 1)
        f["max_drawdown_so_far"] = mdd
        rets = [math.log(b / a) for a, b in zip(prices, prices[1:], strict=False) if a > 0 and b > 0]
        f["volatility"] = (sum(r * r for r in rets) / len(rets)) ** 0.5 if rets else 0.0
        f["mcap_sol"] = prices[-1] * rec.supply
        last = trades[-1]
        f["curve_progress"] = (pd.curve_progress_pct(int(last.r_tokens * 10**pd.TOKEN_DECIMALS))
                               if last.r_tokens is not None else None)
    else:
        for k in ("price_sol", "price_change", "max_drawdown_so_far", "volatility", "mcap_sol", "curve_progress"):
            f[k] = None
            missing.append(k)

    # creator
    supply = rec.supply or 1.0
    creator_buys = [t for t in buys if t.trader == rec.creator]
    first_slot = rec.created.slot or rec.first_slot
    init_tokens = rec.created.initial_buy_tokens
    if init_tokens is None:
        init_tokens = sum(t.token_amount for t in creator_buys if first_slot is not None and t.slot == first_slot)
    f["creator_initial_buy_pct"] = 100 * (init_tokens or 0.0) / supply
    f["creator_sells"] = sum(1 for t in sells if t.trader == rec.creator)
    f["creator_sold_pct_of_bought"] = (
        sum(t.token_amount for t in sells if t.trader == rec.creator)
        / max(sum(t.token_amount for t in creator_buys), 1e-9)) if creator_buys else 0.0
    cs = rec.extra.get("creator_stats")
    f["creator_prior_launches"] = cs["prior_launches"] if cs else None
    f["creator_rug_rate"] = cs["rug_rate"] if cs else None
    if cs is None:
        missing.append("creator_history")

    # holders / clusters / wash (local, always available)
    h = holder_stats(rec, ts)
    f.update({k: h[k] for k in ("top1_pct", "top5_pct", "top10_pct", "creator_pct")})
    f["holders"] = h["holders"]
    c = cluster_stats(rec, cfg.gates.clusters.early_slots, ts)
    f["insider_supply_pct"], f["sniper_count"] = c.insider_supply_pct, c.sniper_count
    f["same_slot_buyers"] = c.same_slot_buyers
    f["bundler_share"] = c.same_slot_buyers / max(len(buyers), 1)
    w = wash_stats(rec, ts, cfg.gates.wash.round_trip_tolerance)
    f["round_trip_wallets"], f["volume_per_wallet_sol"] = w["round_trip_wallets"], w["volume_per_wallet_sol"]

    # smart wallets
    sm = [t for t in buys if t.trader in smart_wallets]
    f["smart_wallet_count"] = len({t.trader for t in sm})
    f["smart_wallet_buy_share"] = len(sm) / len(buys) if buys else 0.0

    # regime
    tm = _time.gmtime(ts)
    f["hour_utc"], f["dow"] = tm.tm_hour, tm.tm_wday
    f["launch_rate_1h"] = regime.get("launch_rate_1h")
    f["graduation_rate_1h"] = regime.get("graduation_rate_1h")

    # network-derived (only if fetched by snapshot time)
    fetched_ts = rec.extra.get("gates_ts")
    if fetched_ts is not None and fetched_ts <= ts:
        rc = rec.extra.get("rugcheck") or {}
        f["rugcheck_score"] = rc.get("score_normalised")
        f["rugcheck_danger"] = rc.get("danger_count")
        md = rec.extra.get("metadata") or {}
        f["meta_has_image"] = md.get("meta_has_image")
        f["meta_has_socials"] = md.get("meta_has_socials")
        f["duplicate_names"] = md.get("duplicate_names")
    else:
        for k in ("rugcheck_score", "rugcheck_danger", "meta_has_image", "meta_has_socials", "duplicate_names"):
            f[k] = None
    for k in ("rugcheck_score", "meta_has_image", "launch_rate_1h"):
        if f.get(k) is None and k not in missing:
            missing.append(k)
    if not trades:
        missing.append("no_trades")
    f["data_complete"] = all(f.get(k) is not None for k in KEY_FEATURES) and bool(trades)
    return f, missing
