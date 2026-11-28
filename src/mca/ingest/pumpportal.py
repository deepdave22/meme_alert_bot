"""PumpPortal free data stream: new-token + migration events only.

Verified 2026-11-28 (see tests/fixtures/pumpportal/):
- `{"method":"subscribeNewToken"}` / `{"method":"subscribeMigration"}` work WITHOUT an API key.
- `subscribeTokenTrade` is refused without a key funded with >=0.02 SOL and is metered
  (0.01 SOL / 10k messages) => NOT used (no paid services). Trades come from `solana_logs`.
- Docs: use ONE connection, <200 subscribe msgs/s; bans expire hourly.
"""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator, Callable
from typing import Any

from websockets.asyncio.client import ClientConnection

from mca.ingest.base import DataSource
from mca.ingest.ws import ReconnectingWS
from mca.models import Event, Migrated, TokenCreated
from mca.util.metrics import METRICS

MIGRATION_TX_TYPES = {"migrate", "migration", "complete"}


def parse_pumpportal(msg: dict[str, Any], recv_ts: float) -> list[Event]:
    """Normalize one PumpPortal message (pure function). Unknown shapes are ignored and counted."""
    if not isinstance(msg, dict) or "mint" not in msg:
        return []  # subscription acks: {"message": "..."}
    tx = str(msg.get("txType", "")).lower()
    if tx == "create":
        v_sol, v_tok = msg.get("vSolInBondingCurve"), msg.get("vTokensInBondingCurve")
        return [TokenCreated(
            ts=recv_ts, mint=msg["mint"], name=msg.get("name", ""), symbol=msg.get("symbol", ""),
            uri=msg.get("uri", ""), creator=msg.get("traderPublicKey", ""),
            bonding_curve=msg.get("bondingCurveKey", ""), signature=msg.get("signature", ""),
            initial_buy_tokens=msg.get("initialBuy"), initial_buy_sol=msg.get("solAmount"),
            v_sol=v_sol, v_tokens=v_tok, source="pumpportal")]
    if tx in MIGRATION_TX_TYPES:
        return [Migrated(ts=recv_ts, mint=msg["mint"], signature=msg.get("signature", ""),
                         pool=str(msg.get("pool", "")), source="pumpportal")]
    METRICS.inc("pumpportal_unknown_messages")
    return []


class PumpPortalSource(DataSource):
    """Free PumpPortal creates + migrations over one websocket."""

    name = "pumpportal"

    def __init__(self, url: str, base_s: float = 1.0, max_s: float = 60.0, idle_timeout_s: float = 120.0,
                 clock: Callable[[], float] | None = None) -> None:
        self._clock = clock or time.time
        self.ws = ReconnectingWS(self.name, url, self._subscribe, base_s, max_s, idle_timeout_s)

    async def _subscribe(self, ws: ClientConnection) -> None:
        await ws.send(json.dumps({"method": "subscribeNewToken"}))
        await ws.send(json.dumps({"method": "subscribeMigration"}))

    async def events(self) -> AsyncIterator[Event]:
        async for raw in self.ws.messages():
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                METRICS.inc("json_errors")
                continue
            for ev in parse_pumpportal(msg, self._clock()):
                yield ev

    async def close(self) -> None:
        self.ws.stop()
