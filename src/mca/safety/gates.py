"""Hard-gate pipeline. Each gate returns GateResult{passed, reason_code, details}; every result is stored.

Order is cheapest first. Local gates (use only our own trade stream / DB) run before network gates
(RPC, RugCheck, metadata). This differs from the numbering in the spec on purpose: the free public
RPC and RugCheck have tight limits, so a coin already rejected locally never costs an API call.

Network gates degrade gracefully: if data is unavailable they PASS with `degraded=True` and the alert
shows the missing data. In offline mode (replay/backtest) network gates reuse results stored during the
live run (deterministic) or degrade.
"""

from __future__ import annotations

import asyncio
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

import httpx

from mca.config import AppConfig
from mca.db.repo import Repo
from mca.models import GateResult
from mca.safety.clusters import cluster_stats
from mca.safety.creator_history import creator_stats
from mca.safety.onchain import SolanaRpc
from mca.safety.rugcheck import RugcheckClient
from mca.tracking.token_tracker import TokenRecord
from mca.util.metrics import METRICS


@dataclass
class GateContext:
    rec: TokenRecord
    now: float
    cfg: AppConfig
    repo: Repo
    rpc: SolanaRpc | None = None
    rugcheck: RugcheckClient | None = None
    http: httpx.AsyncClient | None = None
    offline: bool = False
    stored: dict[str, dict[str, Any]] = field(default_factory=dict)  # gate -> stored result (offline)


def holder_stats(rec: TokenRecord, upto_ts: float) -> dict[str, float]:
    """Top-N holder % of total supply from trade-derived balances (bonding curve excluded by construction).

    Limitation: tokens moved by plain transfers (not curve trades) are invisible here.
    """
    bal: dict[str, float] = {}
    for t in rec.trades:
        if t.ts > upto_ts:
            break
        bal[t.trader] = bal.get(t.trader, 0.0) + (t.token_amount if t.is_buy else -t.token_amount)
    vals = sorted((v for v in bal.values() if v > 0), reverse=True)
    supply = rec.supply or 1.0
    return {
        "top1_pct": 100 * sum(vals[:1]) / supply,
        "top5_pct": 100 * sum(vals[:5]) / supply,
        "top10_pct": 100 * sum(vals[:10]) / supply,
        "holders": float(len(vals)),
        "creator_pct": 100 * max(bal.get(rec.creator, 0.0), 0.0) / supply,
    }


class Gate(ABC):
    name: str = "gate"
    network: bool = False

    def __init__(self, cfg: AppConfig) -> None:
        self.cfg = cfg

    def enabled(self) -> bool:
        return bool(getattr(self.cfg.gates, self.name).enabled)

    @abstractmethod
    async def check(self, ctx: GateContext) -> GateResult:
        """Run the gate."""

    def ok(self, code: str, **details: Any) -> GateResult:
        return GateResult(gate=self.name, passed=True, reason_code=code, details=details)

    def fail(self, code: str, **details: Any) -> GateResult:
        return GateResult(gate=self.name, passed=False, reason_code=code, details=details)

    def degraded(self, code: str, **details: Any) -> GateResult:
        return GateResult(gate=self.name, passed=True, reason_code=code, details=details, degraded=True)


class CurveGate(Gate):
    """Bonding-curve sanity (local, cheapest).

    * Mayhem Mode: pump.fun's own fee-free AI agent trades the coin for 24h (pump.fun/docs/mayhem-mode).
      Its flow is not organic demand and it moves virtual SOL reserves outside constant-product, so the
      curve/cost/label model here does not apply => reject (configurable).
    * Standard curves start at 30 virtual SOL and can never go below it; anything lower is non-standard.
    """

    name = "curve"

    async def check(self, ctx: GateContext) -> GateResult:
        g = self.cfg.gates.curve
        agents = set(g.mayhem_agent_wallets)
        agent_trades, min_v = 0, None
        for t in ctx.rec.trades:
            if t.ts > ctx.now:
                break
            if t.trader in agents:
                agent_trades += 1
            min_v = t.v_sol if min_v is None else min(min_v, t.v_sol)
        d = {"mayhem_agent_trades": agent_trades, "min_v_sol": min_v}
        ctx.rec.extra["mayhem"] = agent_trades > 0
        if g.reject_mayhem and agent_trades:
            return self.fail("CURVE_MAYHEM_MODE", **d)
        if min_v is not None and min_v < g.min_v_sol:
            return self.fail("CURVE_NON_STANDARD", **d)
        return self.ok("CURVE_OK", **d)


class CreatorGate(Gate):
    """Known-bad creator (blocklist / prior rugs in our DB) => reject."""

    name = "creator"

    async def check(self, ctx: GateContext) -> GateResult:
        g = self.cfg.gates.creator
        st = await creator_stats(ctx.repo, ctx.rec.creator, ctx.rec.created_ts)
        d = {"prior_launches": st.prior_launches, "prior_labeled": st.prior_labeled, "prior_rugs": st.prior_rugs,
             "rug_rate": st.rug_rate, "avg_lifespan_min": st.avg_lifespan_min}
        ctx.rec.extra["creator_stats"] = d
        if st.blocked_reason:
            return self.fail("CREATOR_BLOCKLISTED", reason=st.blocked_reason, **d)
        if st.prior_rugs > g.max_prior_rugs:
            return self.fail("CREATOR_PRIOR_RUGS", **d)
        if st.rug_rate is not None and st.prior_labeled >= g.min_prior_launches_for_rate \
                and st.rug_rate > g.max_rug_rate:
            return self.fail("CREATOR_RUG_RATE", **d)
        return self.ok("CREATOR_OK", **d)


class HoldersGate(Gate):
    """Top-10 holder share and creator holding (trade-derived)."""

    name = "holders"

    async def check(self, ctx: GateContext) -> GateResult:
        g = self.cfg.gates.holders
        h = holder_stats(ctx.rec, ctx.now)
        ctx.rec.extra["holders"] = h
        if h["top10_pct"] > g.max_top10_pct:
            return self.fail("TOP10_CONCENTRATION", **h)
        if h["creator_pct"] > g.max_creator_pct:
            return self.fail("CREATOR_HOLDING", **h)
        return self.ok("HOLDERS_OK", **h)


class ClustersGate(Gate):
    """Sniper / same-slot bundle heuristics => insider_supply_pct."""

    name = "clusters"

    async def check(self, ctx: GateContext) -> GateResult:
        g = self.cfg.gates.clusters
        cs = cluster_stats(ctx.rec, g.early_slots, ctx.now)
        d = {"insider_supply_pct": cs.insider_supply_pct, "sniper_count": cs.sniper_count,
             "same_slot_buyers": cs.same_slot_buyers, "sniper_supply_pct": cs.sniper_supply_pct,
             "funding_check": "disabled" if not g.funding_check_enabled else "not_implemented"}
        ctx.rec.extra["clusters"] = d
        if cs.insider_supply_pct > g.max_insider_supply_pct:
            return self.fail("INSIDER_SUPPLY", **d)
        return self.ok("CLUSTERS_OK", **d)


def wash_stats(rec: TokenRecord, upto_ts: float, tol: float) -> dict[str, float]:
    bought: dict[str, float] = {}
    sold: dict[str, float] = {}
    vol = 0.0
    wallets: set[str] = set()
    for t in rec.trades:
        if t.ts > upto_ts:
            break
        wallets.add(t.trader)
        vol += t.sol_amount
        (bought if t.is_buy else sold)[t.trader] = (bought if t.is_buy else sold).get(t.trader, 0.0) + t.token_amount
    rt = [w for w in bought if w in sold and bought[w] > 0 and abs(sold[w] - bought[w]) / bought[w] <= tol
          and w != rec.creator]
    return {"round_trip_wallets": float(len(rt)), "volume_sol": vol, "unique_wallets": float(len(wallets)),
            "volume_per_wallet_sol": vol / len(wallets) if wallets else 0.0}


class WashGate(Gate):
    """Equal-size buy/sell round trips by the same wallets; volume vs unique wallets."""

    name = "wash"

    async def check(self, ctx: GateContext) -> GateResult:
        g = self.cfg.gates.wash
        w = wash_stats(ctx.rec, ctx.now, g.round_trip_tolerance)
        ctx.rec.extra["wash"] = w
        if w["round_trip_wallets"] > g.max_round_trip_wallets:
            return self.fail("WASH_ROUND_TRIPS", **w)
        return self.ok("WASH_OK", **w)


class SellabilityGate(Gate):
    """Best-effort honeypot check.

    On the pump.fun bonding curve the program itself buys back tokens, so a sell path exists unless the
    token program blocks transfers (checked by AuthorityGate). Evidence used: observed successful
    non-creator sells in our stream. A simulated sell (simulateTransaction) would need a signed tx from a
    funded wallet => out of scope (no keys). Marked BEST_EFFORT.
    """

    name = "sellability"

    async def check(self, ctx: GateContext) -> GateResult:
        sells = [t for t in ctx.rec.trades if not t.is_buy and t.ts <= ctx.now and t.trader != ctx.rec.creator]
        d = {"observed_non_creator_sells": len(sells), "migrated": ctx.rec.migrated_ts is not None,
             "best_effort": True}
        ctx.rec.extra["sellability"] = d
        if sells:
            return self.ok("SELL_OBSERVED", **d)
        if self.cfg.gates.sellability.require_observed_sell:
            return self.fail("NO_SELL_OBSERVED", **d)
        return self.ok("SELL_PATH_ASSUMED_CURVE", **d)


class AuthorityGate(Gate):
    """Mint/freeze authority revoked; no risky Token-2022 extensions (RPC)."""

    name = "authority"
    network = True

    async def check(self, ctx: GateContext) -> GateResult:
        if ctx.offline:
            return _from_stored(self, ctx)
        if ctx.rpc is None:
            return self.degraded("RPC_DISABLED")
        try:
            mi = await ctx.rpc.mint_info(ctx.rec.mint)
        except Exception as e:  # noqa: BLE001
            return self.degraded("RPC_UNAVAILABLE", error=type(e).__name__)
        if mi is None:
            return self.degraded("MINT_NOT_FOUND")
        if mi.supply > 0:
            ctx.rec.supply = mi.supply
        risky = [e for e in mi.extensions if e in self.cfg.gates.authority.risky_extensions]
        d = {"program": mi.program, "mint_authority": mi.mint_authority, "freeze_authority": mi.freeze_authority,
             "extensions": mi.extensions, "supply": mi.supply}
        if mi.mint_authority:
            return self.fail("MINT_AUTHORITY_ACTIVE", **d)
        if mi.freeze_authority:
            return self.fail("FREEZE_AUTHORITY_ACTIVE", **d)
        if risky:
            return self.fail("RISKY_TOKEN2022_EXTENSION", risky=risky, **d)
        return self.ok("AUTHORITY_OK", **d)


class RugcheckGate(Gate):
    """RugCheck report: rugged flag and 'danger' risks (excluding ones our own gates cover)."""

    name = "rugcheck"
    network = True

    def enabled(self) -> bool:
        return self.cfg.gates.rugcheck.enabled and self.cfg.rugcheck.enabled

    async def check(self, ctx: GateContext) -> GateResult:
        if ctx.offline:
            r = _from_stored(self, ctx)
            ctx.rec.extra["rugcheck"] = r.details
            return r
        if ctx.rugcheck is None:
            return self.degraded("RUGCHECK_DISABLED")
        rep = await ctx.rugcheck.get(ctx.rec.mint)
        if rep is None:
            ctx.rec.extra["rugcheck"] = {}
            return self.degraded("RUGCHECK_UNAVAILABLE")
        g = self.cfg.gates.rugcheck
        dangers = rep.danger_risks(g.ignore_risk_names)
        d = {"score_normalised": rep.score_normalised, "rugged": rep.rugged, "danger_count": len(dangers),
             "dangers": [x.get("name") for x in dangers], "graph_insiders": rep.graph_insiders,
             "total_holders": rep.total_holders, "source": rep.source,
             "risks": [{"name": x.get("name"), "level": x.get("level")} for x in rep.risks]}
        ctx.rec.extra["rugcheck"] = d
        if g.reject_if_rugged and rep.rugged:
            return self.fail("RUGCHECK_RUGGED", **d)
        if len(dangers) > g.max_danger_risks:
            return self.fail("RUGCHECK_DANGER_RISKS", **d)
        return self.ok("RUGCHECK_OK", **d)


class MetadataGate(Gate):
    """Metadata fetchable with name/symbol/image; duplicate-name spam. Feature unless `hard_gate`."""

    name = "metadata"
    network = True

    async def check(self, ctx: GateContext) -> GateResult:
        g = self.cfg.gates.metadata
        c = ctx.rec.created
        dupes = await ctx.repo.count_name_dupes(c.name, c.symbol, c.ts - g.duplicate_name_window_h * 3600, c.ts)
        d: dict[str, Any] = {"duplicate_names": dupes, "has_name": bool(c.name), "has_symbol": bool(c.symbol)}
        if ctx.offline:
            stored = ctx.stored.get(self.name, {})
            d.update({k: v for k, v in (stored.get("details") or {}).items() if k.startswith("meta_")})
        elif ctx.http is not None and c.uri.startswith("http"):
            j, err = await fetch_metadata(ctx.http, c.uri, g.ipfs_gateways, g.timeout_s)
            d.update({"meta_fetched": j is not None, "meta_has_image": bool(j and j.get("image")),
                      "meta_has_socials": bool(j and any(j.get(k) for k in ("twitter", "telegram", "website")))})
            if err:
                d["meta_error"] = err
        ctx.rec.extra["metadata"] = d
        extreme = (not c.name and not c.symbol) or dupes > g.max_duplicate_names
        if g.hard_gate and extreme:
            return self.fail("METADATA_EXTREME", **d)
        return self.ok("METADATA_CHECKED", **d)


def metadata_urls(uri: str, gateways: list[str]) -> list[str]:
    """Rewrite `.../ipfs/<cid>` URIs onto working gateways (in order); other URIs are used as-is."""
    if "/ipfs/" in uri:
        cid = uri.split("/ipfs/", 1)[1]
        return [f"{g.rstrip('/')}/{cid}" for g in gateways] or [uri]
    return [uri]


async def fetch_metadata(http: httpx.AsyncClient, uri: str, gateways: list[str],
                         timeout_s: float) -> tuple[dict[str, Any] | None, str | None]:
    """Fetch token metadata JSON, trying gateways in order. Returns (json or None, last error)."""
    err: str | None = None
    for url in metadata_urls(uri, gateways):
        try:
            r = await http.get(url, timeout=timeout_s)
            if r.status_code == 200:
                j = r.json()
                if isinstance(j, dict):
                    return j, None
            err = f"HTTP {r.status_code}"
        except Exception as e:  # noqa: BLE001
            err = type(e).__name__
    return None, err


def _from_stored(gate: Gate, ctx: GateContext) -> GateResult:
    s = ctx.stored.get(gate.name)
    if not s:
        return gate.degraded("OFFLINE_NO_STORED_RESULT")
    return GateResult(gate=gate.name, passed=bool(s["passed"]), reason_code=str(s["reason_code"]),
                      details=dict(s.get("details") or {}), degraded=bool(s.get("degraded")))


def build_gates(cfg: AppConfig) -> list[Gate]:
    """Gates in execution order (cheapest first)."""
    return [g for g in (CurveGate(cfg), CreatorGate(cfg), HoldersGate(cfg), ClustersGate(cfg), WashGate(cfg),
                        SellabilityGate(cfg), AuthorityGate(cfg), RugcheckGate(cfg), MetadataGate(cfg))
            if g.enabled()]


class GatePipeline:
    """Runs gates in order; stops at the first rejection (remaining gates are skipped to save API quota)."""

    def __init__(self, cfg: AppConfig, gates: list[Gate] | None = None) -> None:
        self.cfg = cfg
        self.gates = gates if gates is not None else build_gates(cfg)

    async def run(self, ctx: GateContext) -> list[GateResult]:
        results: list[GateResult] = []
        t_start = time.perf_counter()
        for g in self.gates:
            t0 = time.perf_counter()
            remaining = self.cfg.decision.gate_budget_ms / 1000 - (t0 - t_start)
            try:
                if g.network and not ctx.offline:
                    res = await asyncio.wait_for(g.check(ctx), timeout=max(remaining, 0.5))
                else:
                    res = await g.check(ctx)
            except TimeoutError:
                res = g.degraded("GATE_TIMEOUT")
            except Exception as e:  # noqa: BLE001 - a broken gate must not block alerting
                res = g.degraded("GATE_ERROR", error=type(e).__name__)
            res.latency_ms = (time.perf_counter() - t0) * 1000
            METRICS.observe(f"gate_ms_{g.name}", res.latency_ms)
            if not res.passed:
                METRICS.inc(f"gate_reject_{g.name}")
            if res.degraded:
                METRICS.inc(f"gate_degraded_{g.name}")
            results.append(res)
            if not res.passed:
                break
        METRICS.observe("gate_pipeline_ms", (time.perf_counter() - t_start) * 1000)
        return results
