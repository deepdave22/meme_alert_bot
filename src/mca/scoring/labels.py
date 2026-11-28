"""Outcome labels from the recorded price path, measured from the price AT ENTRY TIME (never launch price).

For an entry at `entry_ts` and horizon H minutes, using trades with entry_ts < ts <= entry_ts + H:
- max_return   = max(price) / entry_price - 1
- max_drawdown = min(price) / entry_price - 1        (<= 0)
- final_return = last price in window / entry_price - 1
- rugged       = price fell >= rug_drop_from_peak from its peak (peak since entry, incl. entry price)
                 OR creator+insiders sold >= rug_insider_sell_pct of holdings while price fell >= 50%
- tp_before_sl[(tp, sl)] = 1 if +tp reached before -sl, 0 if -sl first, None if neither in window
`complete` is False if the window extends beyond the data we have (token still tracked).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from mca.config import LabelsCfg
from mca.models import Trade


def price_at(trades: Sequence[Trade], ts: float) -> float | None:
    """Last trade price with trade.ts <= ts (no look-ahead)."""
    p = None
    for t in trades:
        if t.ts > ts:
            break
        p = t.price_sol
    return p


def label_entry(trades: Sequence[Trade], entry_ts: float, horizon_min: int, cfg: LabelsCfg,
                insiders: set[str], data_end_ts: float, entry_price: float | None = None) -> dict[str, Any] | None:
    """Compute labels for one entry. Returns None if there is no entry price."""
    ep = entry_price if entry_price is not None else price_at(trades, entry_ts)
    if not ep or ep <= 0:
        return None
    end = entry_ts + horizon_min * 60
    window = [t for t in trades if entry_ts < t.ts <= end]
    prices = [t.price_sol for t in window if t.price_sol > 0]
    hi = max(prices, default=ep)
    lo = min(prices, default=ep)
    final = prices[-1] if prices else ep

    peak, max_dd_from_peak = ep, 0.0
    for p in prices:
        peak = max(peak, p)
        max_dd_from_peak = min(max_dd_from_peak, p / peak - 1)
    rug_price = -max_dd_from_peak >= cfg.rug_drop_from_peak

    # insider dump: holdings at entry vs sold within window
    held: dict[str, float] = {}
    for t in trades:
        if t.ts > entry_ts:
            break
        if t.trader in insiders:
            held[t.trader] = held.get(t.trader, 0.0) + (t.token_amount if t.is_buy else -t.token_amount)
    held_total = sum(max(v, 0.0) for v in held.values())
    sold = sum(t.token_amount for t in window if not t.is_buy and t.trader in insiders)
    rug_insider = (held_total > 0 and sold / held_total >= cfg.rug_insider_sell_pct
                   and (lo / ep - 1) <= -cfg.rug_insider_price_drop)

    tp_sl: dict[str, int | None] = {}
    for tp, sl in cfg.tp_sl_pairs:
        res: int | None = None
        for p in prices:
            r = p / ep - 1
            if r >= tp:
                res = 1
                break
            if r <= -sl:
                res = 0
                break
        tp_sl[f"{tp:.2f}/{sl:.2f}"] = res
    return {
        "entry_ts": entry_ts, "entry_price": ep, "horizon_min": horizon_min,
        "max_return": hi / ep - 1, "max_drawdown": lo / ep - 1, "final_return": final / ep - 1,
        "rugged": bool(rug_price or rug_insider), "tp_sl": tp_sl, "complete": data_end_ts >= end,
    }
