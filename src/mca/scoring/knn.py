"""Similar-launch retrieval: kNN in standardized feature space over past labeled launches.

At query time only neighbors whose label window ended before the query time are used (no leakage).
Outputs empirical ranges (P10/P50/P90), P(TP before SL), rug rate and an expected net return of the
configured scalp computed from the neighbors' realized outcomes minus a cost estimate.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

from mca.config import PaperCfg
from mca.scoring.dataset import KNN_FEATURES


@dataclass
class NeighborSummary:
    count: int
    up_p10: float | None
    up_p50: float | None
    up_p90: float | None
    dn_p10: float | None
    dn_p50: float | None
    dn_p90: float | None
    median_final: float | None
    rug_rate: float | None
    p_tp_before_sl: float | None
    expected_net: float | None
    pool: int = 0  # eligible labeled launches the k neighbours were drawn from


def _empty() -> NeighborSummary:
    return NeighborSummary(0, None, None, None, None, None, None, None, None, None, None)


def round_trip_cost_pct(cfg: PaperCfg, v_sol: float = 30.0) -> float:
    """Approximate round-trip cost (fees + slippage + impact + priority) as a fraction of size."""
    impact = cfg.size_sol / v_sol
    return (2 * cfg.fee_bps_per_side / 1e4 + 2 * cfg.extra_slippage_bps / 1e4 + 2 * impact
            + 2 * cfg.priority_fee_sol / cfg.size_sol)


class KnnIndex:
    def __init__(self, df: pd.DataFrame, horizon_min: int = 15) -> None:
        self.h = horizon_min
        need = [f"max_return_{self.h}m", f"max_drawdown_{self.h}m", f"complete_{self.h}m"]
        ok = df.dropna(subset=[c for c in need if c in df.columns]) if all(c in df.columns for c in need) else df.iloc[0:0]
        ok = ok[ok[f"complete_{self.h}m"].astype(bool)] if not ok.empty else ok
        self.df = ok.reset_index(drop=True)
        x = self.df[KNN_FEATURES].astype(float) if not self.df.empty else pd.DataFrame(columns=KNN_FEATURES)
        self.mu = x.mean()
        self.sd = x.std().replace(0, 1).fillna(1)
        self.x = ((x - self.mu) / self.sd).fillna(0).to_numpy()
        self.end_ts = (self.df["entry_ts"] + self.h * 60).to_numpy() if not self.df.empty else np.array([])

    def __len__(self) -> int:
        return len(self.df)

    def query(self, feats: dict[str, Any], k: int, now_ts: float, paper: PaperCfg) -> NeighborSummary:
        if len(self.df) == 0:
            return _empty()
        q = np.array([float(feats.get(c) or 0.0) for c in KNN_FEATURES])
        qz = np.nan_to_num((q - self.mu.to_numpy()) / self.sd.to_numpy())
        valid = self.end_ts <= now_ts
        if not valid.any():
            return _empty()
        pool = int(valid.sum())
        d = np.linalg.norm(self.x[valid] - qz, axis=1)
        idx = np.flatnonzero(valid)[np.argsort(d, kind="stable")[:k]]
        nb = self.df.iloc[idx]
        up = nb[f"max_return_{self.h}m"].to_numpy(float)
        dn = nb[f"max_drawdown_{self.h}m"].to_numpy(float)
        fin = nb[f"final_return_{self.h}m"].to_numpy(float)
        rug = nb[f"rugged_{self.h}m"].to_numpy(float)
        tps = nb.get(f"tp_before_sl_{self.h}m")
        tp_arr = tps.to_numpy(float) if tps is not None else np.full(len(nb), np.nan)
        resolved = ~np.isnan(tp_arr)
        p_tp = float(np.nanmean(tp_arr)) if resolved.any() else None
        cost = round_trip_cost_pct(paper)
        realized = np.where(resolved, np.where(tp_arr == 1, paper.take_profit, -paper.stop_loss),
                            np.clip(fin, -paper.stop_loss, paper.take_profit))
        q10, q50, q90 = np.quantile(up, [0.1, 0.5, 0.9])
        d10, d50, d90 = np.quantile(dn, [0.1, 0.5, 0.9])
        return NeighborSummary(
            count=len(nb), up_p10=float(q10), up_p50=float(q50), up_p90=float(q90),
            dn_p10=float(d10), dn_p50=float(d50), dn_p90=float(d90), median_final=float(np.median(fin)),
            rug_rate=float(rug.mean()), p_tp_before_sl=p_tp, expected_net=float(realized.mean() - cost),
            pool=pool)
