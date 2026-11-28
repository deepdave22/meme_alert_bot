"""Daily report (Telegram + file): alerts, paper PnL net of costs, rug rate, rules-score calibration, ML status."""

from __future__ import annotations

import html
import json
import statistics
import time
from pathlib import Path
from typing import Any

from mca.config import AppConfig
from mca.db.repo import Repo
from mca.paper.costs import india_after_tax


def _max_drawdown(xs: list[float]) -> float:
    peak = cum = mdd = 0.0
    for x in xs:
        cum += x
        peak = max(peak, cum)
        mdd = min(mdd, cum - peak)
    return mdd


async def build_report(repo: Repo, cfg: AppConfig, since: float, until: float, scorer: Any = None) -> dict[str, Any]:
    alerts = await repo.alerts_between(since, until)
    papers = [p for p in await repo.paper_trades(since, until) if p["status"] == "CLOSED"]
    nets = [float(p["net_return"]) for p in papers]
    net_sol = [float(p["net_sol"]) for p in papers]
    labels = await repo.all_labels()
    alert_mints = {a["mint"] for a in alerts}
    alert_labels = [lab for lab in labels if lab["entry_kind"] == "alert" and lab["mint"] in alert_mints
                    and lab["horizon_min"] == 15 and lab["complete"]]
    # calibration: rules opportunity bucket -> realized 15m outcomes (all scored tokens, not just alerts)
    lab_idx = {(lab["mint"], lab["entry_kind"]): lab for lab in labels if lab["horizon_min"] == 15 and lab["complete"]}
    buckets: dict[int, list[dict[str, Any]]] = {}
    for d in await repo.all_decisions():
        if d["opportunity"] is None or not (since <= d["ts"] < until):
            continue
        lab = lab_idx.get((d["mint"], f"snap{d['offset_s']}"))
        if lab:
            buckets.setdefault(int(d["opportunity"] // 20) * 20, []).append(lab)
    calib = {
        f"{b}-{b + 19}": {"n": len(v), "median_max_return": statistics.median(x["max_return"] for x in v),
                          "rug_rate": sum(bool(x["rugged"]) for x in v) / len(v)}
        for b, v in sorted(buckets.items())
    }
    rep: dict[str, Any] = {
        "since": since, "until": until, "launches": await repo.launches_between(since, until),
        "alerts": len(alerts), "paper_closed": len(papers),
        "tp_hit_rate": (sum(p["exit_reason"] == "TP" for p in papers) / len(papers)) if papers else None,
        "win_rate": (sum(x > 0 for x in nets) / len(nets)) if nets else None,
        "avg_net": statistics.fmean(nets) if nets else None,
        "median_net": statistics.median(nets) if nets else None,
        "worst_net": min(nets) if nets else None,
        "total_net_sol": sum(net_sol) if net_sol else 0.0,
        "max_drawdown_sol": _max_drawdown(net_sol),
        "alert_rug_rate": (sum(bool(lab["rugged"]) for lab in alert_labels) / len(alert_labels)) if alert_labels else None,
        "rules_calibration": calib,
        "ml_status": ("ML validated and enabled" if scorer is not None and getattr(scorer, "model", None) is not None
                      else f"ML not validated: {scorer.validation_reason() if scorer else 'n/a'}"),
    }
    if cfg.paper.india_tax_view:
        gross_sells = [float(p["exit_price"] or 0) / float(p["entry_price"] or 1) * cfg.paper.size_sol for p in papers]
        rep["india_after_tax_APPROX_not_tax_advice"] = india_after_tax(net_sol, gross_sells_sol=gross_sells)
    return rep


def _p(x: float | None) -> str:
    return "n/a" if x is None else f"{x * 100:+.1f}%"


def format_report(r: dict[str, Any], title: str = "Daily report") -> str:
    lines = [f"📊 <b>{html.escape(title)}</b>",
             f"launches {r['launches']} · alerts {r['alerts']} · paper closed {r['paper_closed']}",
             f"TP hit {_p(r['tp_hit_rate'])} · win {_p(r['win_rate'])} · alert rug rate {_p(r['alert_rug_rate'])}",
             f"net avg {_p(r['avg_net'])} · median {_p(r['median_net'])} · worst {_p(r['worst_net'])}",
             f"total net {r['total_net_sol']:+.3f} SOL · max DD {r['max_drawdown_sol']:+.3f} SOL",
             "<b>Rules score calibration (15m, all scored):</b>"]
    for b, v in r["rules_calibration"].items():
        lines.append(f"  {b}: n={v['n']} median max {_p(v['median_max_return'])} rug {_p(v['rug_rate'])}")
    if not r["rules_calibration"]:
        lines.append("  (no complete labels yet)")
    lines.append(html.escape(r["ml_status"]))
    if "india_after_tax_APPROX_not_tax_advice" in r:
        t = r["india_after_tax_APPROX_not_tax_advice"]
        lines.append(f"🇮🇳 approx after-tax: {t['after_tax_sol']:+.3f} SOL (tax {t['tax_sol']:.3f}) — "
                     "APPROXIMATE, not tax advice")
    lines.append("<i>Paper results, net of modeled costs. Not financial advice.</i>")
    return "\n".join(lines)


def save_report(r: dict[str, Any], out_dir: str = "data/reports") -> Path:
    p = Path(out_dir)
    p.mkdir(parents=True, exist_ok=True)
    f = p / f"daily-{time.strftime('%Y%m%d', time.gmtime(r['until']))}.json"
    f.write_text(json.dumps(r, indent=1, default=str), encoding="utf-8")
    return f
