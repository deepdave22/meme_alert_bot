"""Cost model for paper trades on the bonding curve.

- Protocol+creator fee per side: default 125 bps (observed on-chain 2026-11-28: 95 + 30 bps).
- Priority/tip fee: fixed SOL per transaction.
- Slippage: constant-product price impact (size vs virtual SOL reserves) + extra bps for latency/competition.
"""

from __future__ import annotations

from dataclasses import dataclass

from mca.config import PaperCfg


@dataclass(frozen=True)
class FillCosts:
    impact_pct: float
    extra_slippage_pct: float
    fee_pct: float
    priority_fee_sol: float


def buy_impact(size_sol: float, v_sol: float) -> float:
    """Avg-price impact of buying `size_sol` on a constant-product curve with virtual SOL reserves v_sol.

    Spot p = S/T. After adding dS: avg price = (S + dS) / T... exact avg price = p * (1 + dS/S).
    """
    return size_sol / v_sol if v_sol > 0 else 0.0


def sell_impact(size_sol: float, v_sol: float) -> float:
    """Avg-price impact of selling tokens worth ~size_sol (fraction of price lost)."""
    return size_sol / (v_sol + size_sol) if v_sol > 0 else 0.0


def entry_costs(cfg: PaperCfg, v_sol: float) -> FillCosts:
    return FillCosts(buy_impact(cfg.size_sol, v_sol), cfg.extra_slippage_bps / 1e4, cfg.fee_bps_per_side / 1e4,
                     cfg.priority_fee_sol)


def exit_costs(cfg: PaperCfg, v_sol: float, size_sol: float) -> FillCosts:
    return FillCosts(sell_impact(size_sol, v_sol), cfg.extra_slippage_bps / 1e4, cfg.fee_bps_per_side / 1e4,
                     cfg.priority_fee_sol)


def net_return(cfg: PaperCfg, entry_spot: float, exit_spot: float, v_sol_entry: float, v_sol_exit: float) -> dict[str, float]:
    """Net return of a round trip given spot prices at fill times (fees, impact, slippage, priority fees)."""
    ec = entry_costs(cfg, v_sol_entry)
    entry_px = entry_spot * (1 + ec.impact_pct + ec.extra_slippage_pct)
    sol_in = cfg.size_sol
    tokens = sol_in * (1 - ec.fee_pct) / entry_px
    gross_exit_value = tokens * exit_spot
    xc = exit_costs(cfg, v_sol_exit, gross_exit_value)
    exit_px = exit_spot * (1 - xc.impact_pct - xc.extra_slippage_pct)
    sol_out = tokens * exit_px * (1 - xc.fee_pct)
    net_sol = sol_out - sol_in - ec.priority_fee_sol - xc.priority_fee_sol
    return {
        "gross_return": exit_spot / entry_spot - 1,
        "net_return": net_sol / sol_in,
        "net_sol": net_sol,
        "entry_fill_px": entry_px,
        "exit_fill_px": exit_px,
        "fees_sol": sol_in * ec.fee_pct + tokens * exit_px * xc.fee_pct,
        "impact_entry_pct": ec.impact_pct,
        "impact_exit_pct": xc.impact_pct,
        "priority_fees_sol": ec.priority_fee_sol + xc.priority_fee_sol,
    }


def india_after_tax(net_sols: list[float], tds_rate: float = 0.01, tax_rate: float = 0.30,
                    gross_sells_sol: list[float] | None = None) -> dict[str, float]:
    """APPROXIMATE India VDA view (not tax advice): 30% flat on each gain, losses not set off, 1% TDS on sells.

    TDS is credited against tax liability in reality; shown separately as a cash-flow drag.
    """
    gains = sum(x for x in net_sols if x > 0)
    losses = sum(x for x in net_sols if x < 0)
    tax = tax_rate * gains
    tds = tds_rate * sum(gross_sells_sol or [])
    return {"pre_tax_sol": gains + losses, "tax_sol": tax, "after_tax_sol": gains + losses - tax,
            "tds_cashflow_sol": tds}
