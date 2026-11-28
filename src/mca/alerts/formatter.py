"""Telegram HTML alert formatting (all dynamic text escaped). Snapshot-tested in tests/test_formatter.py."""

from __future__ import annotations

import html
from dataclasses import dataclass, field
from typing import Any

from mca.models import ScoreResult


def esc(x: Any) -> str:
    return html.escape(str(x), quote=False)


def fmt_pct(x: float | None, signed: bool = True) -> str:
    if x is None:
        return "n/a"
    v = x * 100
    s = f"{v:+.0f}%" if signed else f"{v:.0f}%"
    return s.replace("-", "−")


def fmt_price(p: float | None) -> str:
    if p is None:
        return "n/a"
    return f"{p:.10f}".rstrip("0") if p < 0.001 else f"{p:.6f}"


def fmt_money(x: float) -> str:
    if x >= 1e6:
        return f"{x / 1e6:.1f}M"
    if x >= 1e3:
        return f"{x / 1e3:.1f}k"
    return f"{x:.0f}"


@dataclass
class AlertView:
    mint: str
    symbol: str
    age_s: float
    price_sol: float | None
    mcap_sol: float | None
    sol_usd: float | None
    score: ScoreResult
    gates_passed: int
    gates_total: int
    degraded: list[str] = field(default_factory=list)
    insider_pct: float | None = None
    creator_pct: float | None = None
    sniper_count: int | None = None
    tp: float = 0.30
    sl: float = 0.20
    time_stop_min: float = 10
    horizon_min: int = 15


def links(mint: str) -> list[tuple[str, str]]:
    return [
        ("DexScreener", f"https://dexscreener.com/solana/{mint}"),
        ("Pump.fun", f"https://pump.fun/coin/{mint}"),
        ("RugCheck", f"https://rugcheck.xyz/tokens/{mint}"),
        ("Solscan", f"https://solscan.io/token/{mint}"),
    ]


def keyboard(mint: str, alert_id: int | None) -> dict[str, Any]:
    rows: list[list[dict[str, str]]] = [[{"text": n, "url": u} for n, u in links(mint)]]
    if alert_id is not None:
        rows.append([
            {"text": "👍 Good call", "callback_data": f"fb:good:{alert_id}"},
            {"text": "👎 Bad call", "callback_data": f"fb:bad:{alert_id}"},
            {"text": "🔇 Mute creator", "callback_data": f"fb:mute:{alert_id}"},
        ])
    return {"inline_keyboard": rows}


def format_alert(v: AlertView) -> str:
    """Compact HTML alert following the spec's section-6 layout."""
    s = v.score
    mode = "UNVALIDATED (rules-based)" if not s.validated else "ML (validated)"
    mcap = ""
    if v.mcap_sol is not None:
        mcap = f" · mcap ~${fmt_money(v.mcap_sol * v.sol_usd)}" if v.sol_usd else f" · mcap ~{v.mcap_sol:.0f} SOL"
    lines = [
        f"🪙 <b>${esc(v.symbol or '?')}</b> · age {v.age_s:.0f}s · price {fmt_price(v.price_sol)} SOL{mcap}",
        f"🧪 Mode: {esc(mode)}   |   Confidence: <b>{esc(s.confidence.value)}</b>",
        f"<i>{esc(s.confidence_reason)}</i>",
        "",
    ]
    rug_bits = []
    if v.insider_pct is not None:
        rug_bits.append(f"insider supply {v.insider_pct:.0f}%")
    if v.creator_pct is not None:
        rug_bits.append(f"creator holds {v.creator_pct:.0f}%")
    if v.sniper_count:
        rug_bits.append(f"{v.sniper_count} early snipers")
    rug_label = "Rug-risk score" if not s.validated else "Rug risk"
    unit = "/100" if not s.validated else "%"
    lines.append(f"⚠️ {rug_label}: {s.rug_risk:.0f}{unit}  ({esc(' · '.join(rug_bits) or 'n/a')})")
    gl = f"✅ Gates: {v.gates_passed}/{v.gates_total} passed"
    if v.degraded:
        gl += f" · ⚠️ missing data: {esc(', '.join(v.degraded))}"
    lines.append(gl)
    lines.append("")
    if s.upside.p50 is not None or s.downside.p50 is not None:
        lines.append(f"📈 Upside (next {v.horizon_min}m): likely {fmt_pct(s.upside.p50)} · P90 {fmt_pct(s.upside.p90)}")
        lines.append(f"📉 Downside (next {v.horizon_min}m): likely {fmt_pct(s.downside.p50)} · P90 {fmt_pct(s.downside.p10)}")
    else:
        lines.append(f"📈📉 Up/downside (next {v.horizon_min}m): n/a — not enough labeled similar launches yet")
    tpsl = f"+{v.tp * 100:.0f}% before −{v.sl * 100:.0f}%"
    lines.append(f"🎯 P({tpsl}): {fmt_pct(s.p_tp_before_sl, signed=False) if s.p_tp_before_sl is not None else 'n/a'}")
    exp = (f"{s.expected_net_pct * 100:+.1f}%".replace("-", "−") + " expected"
           if s.expected_net_pct is not None else "n/a")
    lines.append(f"💸 Est. net of costs @ TP+{v.tp * 100:.0f}/SL−{v.sl * 100:.0f}/{v.time_stop_min:.0f}m: {exp}")
    lines.append("")
    if s.similar_count:
        lines.append(
            f"Similar past launches: {s.similar_count} · median {fmt_pct(s.similar_median_return)} · "
            f"{fmt_pct(s.similar_rug_rate, signed=False)} rugged")
    lines.append(f"Why alert: {esc(', '.join(s.why))}")
    lines.append(f"Opportunity score {s.opportunity_score:.0f}/100 · <code>{esc(v.mint)}</code>")
    lines.append("<i>Not financial advice. Paper-tracked automatically.</i>")
    return "\n".join(lines)


def format_followup(symbol: str, minutes: int, ret: float | None, max_ret: float | None,
                    max_dd: float | None, rugged: bool | None) -> str:
    rug = " · ☠️ rug pattern" if rugged else ""
    return (f"⏱ <b>${esc(symbol)}</b> +{minutes}m: now {fmt_pct(ret)} · max {fmt_pct(max_ret)} · "
            f"worst {fmt_pct(max_dd)} (from alert price){rug}")
