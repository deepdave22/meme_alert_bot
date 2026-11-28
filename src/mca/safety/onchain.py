"""Solana JSON-RPC checks (free public endpoint by default; an optional free-tier key URL via .env).

Verified response shapes (tests/fixtures/rpc/): getAccountInfo jsonParsed for pump.fun mints returns
program "spl-token-2022" with extensions [metadataPointer, tokenMetadata]; mint/freeze authority null.
Note: the public RPC rate-limits `getTokenLargestAccounts` per method (HTTP 429 observed), so holder
concentration is computed from our own trade stream instead (see gates.HoldersGate).
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from typing import Any

from mca.config import RpcCfg
from mca.ingest.pump_decoder import BondingCurveState, decode_bonding_curve
from mca.util.http import ResilientClient


@dataclass
class MintInfo:
    program: str
    mint_authority: str | None
    freeze_authority: str | None
    supply: float  # whole tokens
    decimals: int
    extensions: list[str] = field(default_factory=list)
    extension_states: dict[str, Any] = field(default_factory=dict)


def parse_mint_info(resp: dict[str, Any]) -> MintInfo | None:
    """Parse a getAccountInfo(jsonParsed) response for a mint. None if not found / not a mint."""
    value = (resp.get("result") or {}).get("value")
    if not value:
        return None
    data = value.get("data")
    if not isinstance(data, dict) or data.get("parsed", {}).get("type") != "mint":
        return None
    info = data["parsed"]["info"]
    exts = info.get("extensions") or []
    decimals = int(info.get("decimals", 6))
    return MintInfo(
        program=data.get("program", ""),
        mint_authority=info.get("mintAuthority"),
        freeze_authority=info.get("freezeAuthority"),
        supply=int(info.get("supply", "0")) / 10**decimals,
        decimals=decimals,
        extensions=[e.get("extension", "") for e in exts],
        extension_states={e.get("extension", ""): e.get("state") for e in exts},
    )


class SolanaRpc:
    """Minimal async JSON-RPC client with limiter/breaker/retries."""

    def __init__(self, cfg: RpcCfg, url: str | None = None, client: ResilientClient | None = None) -> None:
        self.url = url or cfg.http_url
        self.http = client or ResilientClient("rpc", cfg.timeout_s, 1.0 / max(cfg.max_rps, 0.1),
                                              fail_threshold=cfg.breaker_fail_threshold,
                                              reset_s=cfg.breaker_reset_s)

    async def call(self, method: str, params: list[Any]) -> dict[str, Any]:
        resp: dict[str, Any] = await self.http.request_json(
            "POST", self.url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        if "error" in resp:
            raise RuntimeError(f"rpc error {method}: {resp['error'].get('code')}")
        return resp

    async def mint_info(self, mint: str) -> MintInfo | None:
        return parse_mint_info(await self.call("getAccountInfo", [mint, {"encoding": "jsonParsed"}]))

    async def bonding_curve(self, address: str) -> BondingCurveState | None:
        resp = await self.call("getAccountInfo", [address, {"encoding": "base64"}])
        value = (resp.get("result") or {}).get("value")
        if not value:
            return None
        return decode_bonding_curve(base64.b64decode(value["data"][0]))

    async def aclose(self) -> None:
        await self.http.aclose()
