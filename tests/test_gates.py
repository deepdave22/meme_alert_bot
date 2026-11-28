"""Each gate: a good coin and a known-bad coin. RPC/RugCheck/metadata use REAL recorded responses.

Known-bad real mints for the authority gate: USDC (active mint+freeze authority) and PYUSD (Token-2022
with transferFeeConfig / permanentDelegate / transferHook) — real tokens, used only as on-chain examples.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from conftest import CREATOR, T0, created, load_json, record_with, trade

from mca.config import AppConfig
from mca.db.repo import Repo
from mca.safety import gates as g
from mca.safety.onchain import SolanaRpc, parse_mint_info
from mca.safety.rugcheck import RugcheckClient, parse_report

GOOD = "F1R2kGvamB8eUyCTDwcwZA5ApfF8c5jraGruFBmSpump"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
PYUSD = "2b1kV6DkPAnxd5ixfnxCpjxmKwqjjaYmCZfHsFu24GXo"


class FakeRpc(SolanaRpc):
    def __init__(self, mint_file: str) -> None:
        self.resp = load_json(mint_file)

    async def mint_info(self, mint: str):  # type: ignore[no-untyped-def]
        return parse_mint_info(self.resp)


class FakeRugcheck(RugcheckClient):
    def __init__(self, body: dict[str, Any] | None) -> None:
        self.body = body

    async def get(self, mint: str):  # type: ignore[no-untyped-def]
        return parse_report(self.body, True) if self.body is not None else None


def ctx(rec: Any, cfg: AppConfig, repo: Repo, **kw: Any) -> g.GateContext:
    return g.GateContext(rec=rec, now=T0 + 30, cfg=cfg, repo=repo, **kw)


def healthy_trades(mint: str) -> list[Any]:
    ts = [trade(mint, T0 + 0.5, CREATOR, True, 0.5, 15e6, 3.0e-8, slot=100)]
    for i in range(20):
        ts.append(trade(mint, T0 + 5 + i, f"Buyer{i}", True, 0.3, 9e6, 3.1e-8 + i * 1e-10, slot=120 + i))
    ts.append(trade(mint, T0 + 26, "Buyer3", False, 0.1, 3e6, 3.2e-8, slot=150))
    return ts


@pytest.mark.parametrize("mint_file,ok,code", [
    (f"rpc/mint_{GOOD}.json", True, "AUTHORITY_OK"),
    (f"rpc/mint_{USDC}.json", False, "MINT_AUTHORITY_ACTIVE"),
])
async def test_authority_gate(cfg: AppConfig, repo: Repo, mint_file: str, ok: bool, code: str) -> None:
    rec = record_with(healthy_trades(GOOD), created(GOOD))
    r = await g.AuthorityGate(cfg).check(ctx(rec, cfg, repo, rpc=FakeRpc(mint_file)))
    assert (r.passed, r.reason_code) == (ok, code)


async def test_authority_gate_token2022_risky_extensions(cfg: AppConfig, repo: Repo) -> None:
    resp = load_json(f"rpc/mint_{PYUSD}.json")
    info = resp["result"]["value"]["data"]["parsed"]["info"]
    info["mintAuthority"] = info["freezeAuthority"] = None  # isolate the extension check (modified copy)
    rpc = FakeRpc(f"rpc/mint_{PYUSD}.json")
    rpc.resp = resp
    rec = record_with(healthy_trades(GOOD), created(GOOD))
    r = await g.AuthorityGate(cfg).check(ctx(rec, cfg, repo, rpc=rpc))
    assert not r.passed and r.reason_code == "RISKY_TOKEN2022_EXTENSION"
    assert {"transferFeeConfig", "permanentDelegate", "transferHook"} <= set(r.details["risky"])


async def test_authority_gate_sets_real_supply(cfg: AppConfig, repo: Repo) -> None:
    rec = record_with(healthy_trades(GOOD), created(GOOD))
    await g.AuthorityGate(cfg).check(ctx(rec, cfg, repo, rpc=FakeRpc(f"rpc/mint_{GOOD}.json")))
    assert rec.supply == 2_000_000_000  # this real mint has 2B supply (not the 1B default)


async def test_rugcheck_gate_good_bad_and_unavailable(cfg: AppConfig, repo: Repo) -> None:
    body = load_json(f"rugcheck/report_{GOOD}.json")["body"]
    rec = record_with(healthy_trades(GOOD), created(GOOD))
    good = await g.RugcheckGate(cfg).check(ctx(rec, cfg, repo, rugcheck=FakeRugcheck(body)))
    assert good.passed  # its only danger is "Single holder ownership" (ignored: covered by our holder gate)
    bad_body = json.loads(json.dumps(body))
    bad_body["rugged"] = True  # modified copy of a real report
    bad = await g.RugcheckGate(cfg).check(ctx(rec, cfg, repo, rugcheck=FakeRugcheck(bad_body)))
    assert not bad.passed and bad.reason_code == "RUGCHECK_RUGGED"
    down = await g.RugcheckGate(cfg).check(ctx(rec, cfg, repo, rugcheck=FakeRugcheck(None)))
    assert down.passed and down.degraded and down.reason_code == "RUGCHECK_UNAVAILABLE"


def test_rugcheck_summary_schema_parses() -> None:
    body = load_json(f"rugcheck/summary_{GOOD}.json")["body"]
    rep = parse_report(body, full=False)
    assert rep.score_normalised == 43 and rep.risks[0]["level"] == "danger"


async def test_holders_gate(cfg: AppConfig, repo: Repo) -> None:
    good = record_with(healthy_trades(GOOD), created(GOOD))
    assert (await g.HoldersGate(cfg).check(ctx(good, cfg, repo))).passed
    whale = healthy_trades(GOOD) + [trade(GOOD, T0 + 27, "Whale", True, 20, 600e6, 4e-8)]
    bad = record_with(whale, created(GOOD))
    r = await g.HoldersGate(cfg).check(ctx(bad, cfg, repo))
    assert not r.passed and r.reason_code == "TOP10_CONCENTRATION"


async def test_creator_holding_rejects(cfg: AppConfig, repo: Repo) -> None:
    ts = [trade(GOOD, T0 + 0.5, CREATOR, True, 5, 150e6, 3e-8, slot=100)]
    r = await g.HoldersGate(cfg).check(ctx(record_with(ts, created(GOOD)), cfg, repo))
    assert not r.passed and r.reason_code in ("CREATOR_HOLDING", "TOP10_CONCENTRATION")


async def test_creator_gate_blocklist(cfg: AppConfig, repo: Repo) -> None:
    rec = record_with(healthy_trades(GOOD), created(GOOD))
    assert (await g.CreatorGate(cfg).check(ctx(rec, cfg, repo))).passed
    await repo.block(CREATOR, "known rugger")
    r = await g.CreatorGate(cfg).check(ctx(rec, cfg, repo))
    assert not r.passed and r.reason_code == "CREATOR_BLOCKLISTED"


async def test_creator_gate_prior_rugs(cfg: AppConfig, repo: Repo) -> None:
    for i in range(4):
        m = f"Old{i}"
        await repo.upsert_token(created(m, ts=T0 - 10000 - i))
        await repo.upsert_labels([{"mint": m, "entry_kind": "snap30", "horizon_min": 15, "entry_ts": T0 - 9000,
                                   "entry_price": 1.0, "max_return": 0, "max_drawdown": -0.9, "final_return": -0.9,
                                   "rugged": True, "tp_sl": {}, "complete": True}])
    rec = record_with(healthy_trades(GOOD), created(GOOD))
    r = await g.CreatorGate(cfg).check(ctx(rec, cfg, repo))
    assert not r.passed and r.reason_code == "CREATOR_PRIOR_RUGS"


async def test_clusters_gate_snipers(cfg: AppConfig, repo: Repo) -> None:
    good = record_with(healthy_trades(GOOD), created(GOOD))
    assert (await g.ClustersGate(cfg).check(ctx(good, cfg, repo))).passed
    snipes = [trade(GOOD, T0 + 0.5, f"Sniper{i}", True, 3, 90e6, 3e-8, slot=100 + i % 2) for i in range(5)]
    bad = record_with(snipes, created(GOOD))
    r = await g.ClustersGate(cfg).check(ctx(bad, cfg, repo))
    assert not r.passed and r.reason_code == "INSIDER_SUPPLY"
    assert r.details["sniper_count"] == 5


async def test_wash_gate(cfg: AppConfig, repo: Repo) -> None:
    good = record_with(healthy_trades(GOOD), created(GOOD))
    assert (await g.WashGate(cfg).check(ctx(good, cfg, repo))).passed
    wash = []
    for i in range(8):
        wash.append(trade(GOOD, T0 + 2 + i, f"Wash{i}", True, 1, 30e6, 3e-8))
        wash.append(trade(GOOD, T0 + 3 + i, f"Wash{i}", False, 1, 30e6, 3e-8))
    r = await g.WashGate(cfg).check(ctx(record_with(wash, created(GOOD)), cfg, repo))
    assert not r.passed and r.reason_code == "WASH_ROUND_TRIPS"


async def test_sellability_gate(cfg: AppConfig, repo: Repo) -> None:
    good = record_with(healthy_trades(GOOD), created(GOOD))
    r = await g.SellabilityGate(cfg).check(ctx(good, cfg, repo))
    assert r.passed and r.reason_code == "SELL_OBSERVED" and r.details["best_effort"]
    buys_only = record_with([t for t in healthy_trades(GOOD) if t.is_buy], created(GOOD))
    cfg.gates.sellability.require_observed_sell = True
    r2 = await g.SellabilityGate(cfg).check(ctx(buys_only, cfg, repo))
    assert not r2.passed and r2.reason_code == "NO_SELL_OBSERVED"


async def test_metadata_gate_with_real_payload_and_gateway_rewrite(cfg: AppConfig, repo: Repo) -> None:
    real = load_json("metadata/F1R2_meta.json")
    seen: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(str(req.url))
        if "ipfs.io" in str(req.url):
            return httpx.Response(429, text="gateway only")
        return httpx.Response(200, json=real)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    ev = created(GOOD, uri="https://ipfs.io/ipfs/QmUbreQVXB1Q78zbiADnSxfJeKzYvKcjJYWi2XsphCYFwZ")
    rec = record_with(healthy_trades(GOOD), ev)
    r = await g.MetadataGate(cfg).check(ctx(rec, cfg, repo, http=http))
    assert r.passed and r.details["meta_fetched"] and r.details["meta_has_image"]
    assert seen[0].startswith("https://pump.mypinata.cloud/ipfs/")  # rewritten away from ipfs.io
    cfg.gates.metadata.hard_gate = True
    spam = record_with(healthy_trades(GOOD), created(GOOD, name="", symbol=""))
    r2 = await g.MetadataGate(cfg).check(ctx(spam, cfg, repo))
    assert not r2.passed and r2.reason_code == "METADATA_EXTREME"
    await http.aclose()


async def test_pipeline_stops_at_first_reject_and_degrades_on_error(cfg: AppConfig, repo: Repo) -> None:
    class Boom(g.Gate):
        name = "authority"
        network = True

        async def check(self, c: g.GateContext):  # type: ignore[no-untyped-def]
            raise RuntimeError("x")

    rec = record_with(healthy_trades(GOOD), created(GOOD))
    res = await g.GatePipeline(cfg, [Boom(cfg), g.HoldersGate(cfg)]).run(ctx(rec, cfg, repo))
    assert res[0].degraded and res[0].reason_code == "GATE_ERROR" and res[0].passed
    await repo.block(CREATOR, "x")
    res2 = await g.GatePipeline(cfg, [g.CreatorGate(cfg), g.HoldersGate(cfg)]).run(ctx(rec, cfg, repo))
    assert len(res2) == 1 and not res2[0].passed


MAYHEM_AGENT = "BwWK17cbHxwWBKZkUYvzxLcNQ1YVyaFezduWbtm2de6s"  # pump.fun/docs/mayhem-mode


async def test_curve_gate_ok_on_standard_curve(cfg: AppConfig, repo: Repo) -> None:
    r = await g.CurveGate(cfg).check(ctx(record_with(healthy_trades(GOOD), created(GOOD)), cfg, repo))
    assert r.passed and r.reason_code == "CURVE_OK"


async def test_curve_gate_rejects_mayhem_mode(cfg: AppConfig, repo: Repo) -> None:
    ts = healthy_trades(GOOD)
    ts.insert(3, trade(GOOD, T0 + 6.5, MAYHEM_AGENT, False, 0.01, 4e5, 2.5e-8, v_sol=25.4))
    r = await g.CurveGate(cfg).check(ctx(record_with(ts, created(GOOD)), cfg, repo))
    assert not r.passed and r.reason_code == "CURVE_MAYHEM_MODE" and r.details["mayhem_agent_trades"] == 1


async def test_curve_gate_rejects_drained_curve(cfg: AppConfig, repo: Repo) -> None:
    """Real case ($REA, 2026-11-28): virtual SOL fell from 30 to ~3 within 60 s; normal curves can't go below 30."""
    cfg.gates.curve.reject_mayhem = False
    ts = healthy_trades(GOOD)
    ts.append(trade(GOOD, T0 + 28, "Buyer9", True, 0.01, 1e6, 3e-9, v_sol=3.1))
    r = await g.CurveGate(cfg).check(ctx(record_with(ts, created(GOOD)), cfg, repo))
    assert not r.passed and r.reason_code == "CURVE_NON_STANDARD"
