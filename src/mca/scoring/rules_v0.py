"""Transparent rules-based scores. Labeled UNVALIDATED (rules-based); confidence is always LOW.

opportunity_score = 100 * sum(w_i * clip(x_i / norm_i, 0, 1)) / sum(w_i)
rug_risk          = 100 * sum(w_j * signal_j) / sum(w_j)        (signals in 0..1)
Weights and norms live in config.yaml (rules_v0.*).
"""

from __future__ import annotations

from typing import Any

from mca.config import RulesCfg
from mca.models import Confidence, ScoreResult


def _clip01(x: float) -> float:
    return max(0.0, min(1.0, x))


def _num(f: dict[str, Any], k: str) -> float:
    v = f.get(k)
    return float(v) if isinstance(v, int | float) and not isinstance(v, bool) else 0.0


def opportunity(f: dict[str, Any], cfg: RulesCfg) -> tuple[float, list[str]]:
    sig = {
        "unique_buyers": _num(f, "unique_buyers"),
        "buy_sell_ratio": _num(f, "buy_sell_ratio"),
        "net_sol_flow": _num(f, "net_sol_flow"),
        "trade_rate": _num(f, "trade_rate"),
        "curve_progress": _num(f, "curve_progress"),
        "smart_wallets": _num(f, "smart_wallet_count"),
        "buyer_growth": _num(f, "new_buyers_last_15s"),
    }
    tot_w = sum(cfg.opportunity_weights.values()) or 1.0
    score = 0.0
    for k, w in cfg.opportunity_weights.items():
        score += w * _clip01(sig.get(k, 0.0) / (cfg.opportunity_norms.get(k) or 1.0))
    why = [
        f"{int(sig['unique_buyers'])} unique buyers in {f.get('offset_s')}s",
        f"buy/sell {sig['buy_sell_ratio']:.1f}",
        f"net flow {sig['net_sol_flow']:+.1f} SOL",
    ]
    if sig["smart_wallets"]:
        why.append(f"{int(sig['smart_wallets'])} smart wallets in")
    return 100 * score / tot_w, why


def rug_risk(f: dict[str, Any], cfg: RulesCfg) -> tuple[float, list[str]]:
    n = cfg.rug_norms
    sig = {
        "insider_supply": _clip01(_num(f, "insider_supply_pct") / (n.get("insider_supply") or 40)),
        "creator_holding": _clip01(_num(f, "creator_pct") / (n.get("creator_holding") or 20)),
        "top10_concentration": _clip01(_num(f, "top10_pct") / (n.get("top10_concentration") or 60)),
        "creator_sold": 1.0 if _num(f, "creator_sells") > 0 else 0.0,
        "creator_bad_history": _clip01(_num(f, "creator_rug_rate")),
        "rugcheck_danger": _clip01(_num(f, "rugcheck_danger") / (n.get("rugcheck_danger") or 3)),
        "wash_trading": _clip01(_num(f, "round_trip_wallets") / (n.get("wash_trading") or 5)),
    }
    tot_w = sum(cfg.rug_weights.values()) or 1.0
    risk = sum(w * sig.get(k, 0.0) for k, w in cfg.rug_weights.items()) / tot_w * 100
    reasons = [f"insider supply {_num(f, 'insider_supply_pct'):.0f}%",
               f"creator holds {_num(f, 'creator_pct'):.0f}%",
               f"top10 {_num(f, 'top10_pct'):.0f}%"]
    if _num(f, "sniper_count"):
        reasons.append(f"{int(_num(f, 'sniper_count'))} early snipers")
    if sig["creator_sold"]:
        reasons.append("creator sold")
    if _num(f, "rugcheck_danger"):
        reasons.append(f"{int(_num(f, 'rugcheck_danger'))} RugCheck dangers")
    if sig["wash_trading"]:
        reasons.append(f"{int(_num(f, 'round_trip_wallets'))} round-trip wallets")
    return risk, reasons


def score_rules(f: dict[str, Any], cfg: RulesCfg, gates_passed: bool) -> ScoreResult:
    """Rules-mode score. `should_alert` requires gates passed and both thresholds met."""
    opp, why = opportunity(f, cfg)
    risk, reasons = rug_risk(f, cfg)
    return ScoreResult(
        mode="RULES", validated=False, opportunity_score=round(opp, 1), rug_risk=round(risk, 1),
        rug_reasons=reasons, why=why, confidence=Confidence.LOW,
        confidence_reason="rules-based mode (UNVALIDATED): confidence capped at LOW",
        should_alert=gates_passed and opp >= cfg.alert_min_opportunity and risk <= cfg.alert_max_rug_risk,
    )
