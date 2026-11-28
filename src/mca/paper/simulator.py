"""Paper trades: every alert opens one. Entry = first price at/after (alert_ts + delay) with slippage;
exit by TP / SL / time stop using the recorded trade path. Pure functions => deterministic in replay.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from mca.config import PaperCfg
from mca.models import Trade
from mca.paper.costs import net_return


def simulate(cfg: PaperCfg, trades: Sequence[Trade], signal_ts: float, data_end_ts: float,
             take_profit: float | None = None, stop_loss: float | None = None,
             time_stop_min: float | None = None) -> dict[str, Any]:
    """Simulate one paper trade. Returns a row for `paper_trades` (status OPEN if window not finished)."""
    tp = cfg.take_profit if take_profit is None else take_profit
    sl = cfg.stop_loss if stop_loss is None else stop_loss
    tstop = (cfg.time_stop_min if time_stop_min is None else time_stop_min) * 60
    fill_ts = signal_ts + cfg.entry_delay_s
    entry: Trade | None = None
    last_before: Trade | None = None
    for t in trades:
        if t.ts <= fill_ts:
            last_before = t
            continue
        entry = last_before or t  # price prevailing at fill time
        break
    if entry is None:
        if last_before is not None and data_end_ts >= fill_ts:
            entry = last_before
        else:
            return {"signal_ts": signal_ts, "status": "NO_FILL" if data_end_ts >= fill_ts + tstop else "OPEN"}
    ep, ev = entry.price_sol, entry.v_sol
    if ep <= 0:
        return {"signal_ts": signal_ts, "status": "NO_FILL"}
    end_ts = fill_ts + tstop
    exit_t: Trade | None = None
    reason = ""
    last_in: Trade | None = None
    for t in trades:
        if t.ts <= fill_ts:
            continue
        if t.ts > end_ts:
            break
        if t.price_sol <= 0:
            continue
        last_in = t
        r = t.price_sol / ep - 1
        if r >= tp:
            exit_t, reason = t, "TP"
            break
        if r <= -sl:
            exit_t, reason = t, "SL"
            break
    if exit_t is None:
        if data_end_ts < end_ts:
            return {"signal_ts": signal_ts, "entry_ts": fill_ts, "entry_price": ep, "status": "OPEN"}
        exit_t, reason = (last_in or entry), "TIME"
    xp = exit_t.price_sol
    # SL/TP fills at the crossing trade's price (gaps through the level are realistic on these curves)
    res = net_return(cfg, ep, xp, ev, exit_t.v_sol)
    return {
        "signal_ts": signal_ts, "entry_ts": fill_ts, "entry_price": ep,
        "exit_ts": exit_t.ts if reason != "TIME" else end_ts, "exit_price": xp, "exit_reason": reason,
        "gross_return": res["gross_return"], "net_return": res["net_return"], "net_sol": res["net_sol"],
        "costs": {k: v for k, v in res.items() if k not in ("gross_return", "net_return", "net_sol")},
        "status": "CLOSED",
    }
