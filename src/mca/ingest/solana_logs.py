"""Free trade/creation stream: Solana RPC `logsSubscribe` on the pump.fun program, decoded locally.

Verified 2026-11-28 on the free public endpoint (~245 notifications/s, ~25% are pump trades).
Failed transactions are skipped. Events are emitted in log order.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

from websockets.asyncio.client import ClientConnection

from mca.ingest import pump_decoder as pd
from mca.ingest.base import DataSource
from mca.ingest.ws import ReconnectingWS
from mca.models import Event, Migrated, TokenCreated, Trade
from mca.util.metrics import METRICS


def parse_logs_notification(msg: dict[str, Any], recv_ts: float) -> list[Event]:
    """Convert one `logsNotification` message into normalized events (pure function)."""
    if msg.get("method") != "logsNotification":
        return []
    res = msg["params"]["result"]
    value = res["value"]
    if value.get("err") is not None:
        return []
    sig: str = value["signature"]
    slot = res.get("context", {}).get("slot")
    out: list[Event] = []
    for i, payload in enumerate(pd.iter_program_data(value.get("logs") or [])):
        d = payload[:8]
        try:
            if d == pd.TRADE_EVENT_DISC:
                t = pd.decode_trade(payload)
                tok = t.token_amount / 10**pd.TOKEN_DECIMALS
                price = pd.price_sol_per_token(t.virtual_sol_reserves, t.virtual_token_reserves)
                sol = t.sol_amount / pd.LAMPORTS_PER_SOL
                est = False
                non_sol = t.virtual_sol_reserves == 0  # non-SOL quote curve (verified via account lamports)
                if t.sol_amount == 0 and tok > 0 and not non_sol:  # estimate SOL leg from curve price
                    sol, est = tok * price, True
                out.append(Trade(
                    ts=recv_ts, mint=t.mint, signature=f"{sig}:{i}", slot=slot, chain_ts=t.timestamp,
                    trader=t.user, is_buy=t.is_buy, sol_amount=sol, token_amount=tok, sol_estimated=est,
                    v_sol=t.virtual_sol_reserves / pd.LAMPORTS_PER_SOL,
                    v_tokens=t.virtual_token_reserves / 10**pd.TOKEN_DECIMALS,
                    r_tokens=t.real_token_reserves / 10**pd.TOKEN_DECIMALS, price_sol=price,
                    fee_bps=(t.fee_basis_points or 0) + (t.creator_fee_basis_points or 0)
                    if t.fee_basis_points is not None else None,
                    creator=t.creator, quote_non_sol=non_sol, source="solana_logs"))
            elif d == pd.CREATE_EVENT_DISC:
                c = pd.decode_create(payload)
                out.append(TokenCreated(
                    ts=recv_ts, mint=c.mint, name=c.name, symbol=c.symbol, uri=c.uri,
                    creator=c.creator or c.user, bonding_curve=c.bonding_curve, signature=sig, slot=slot,
                    chain_ts=c.timestamp, source="solana_logs"))
            elif d == pd.COMPLETE_EVENT_DISC:
                cm = pd.decode_complete(payload)
                out.append(Migrated(ts=recv_ts, mint=cm.mint, signature=sig, source="solana_logs"))
        except (ValueError, IndexError):
            METRICS.inc("decode_errors")
    return out


class SolanaLogsSource(DataSource):
    """Firehose of all pump.fun program events via a single websocket subscription."""

    name = "solana_logs"

    def __init__(self, url: str, commitment: str = "confirmed", base_s: float = 1.0, max_s: float = 60.0,
                 idle_timeout_s: float = 60.0, clock: Any = None) -> None:
        import time

        self._clock = clock or time.time
        self.commitment = commitment
        self.ws = ReconnectingWS(self.name, url, self._subscribe, base_s, max_s, idle_timeout_s)

    async def _subscribe(self, ws: ClientConnection) -> None:
        await ws.send(json.dumps({
            "jsonrpc": "2.0", "id": 1, "method": "logsSubscribe",
            "params": [{"mentions": [pd.PUMP_PROGRAM_ID]}, {"commitment": self.commitment}],
        }))

    async def events(self) -> AsyncIterator[Event]:
        async for raw in self.ws.messages():
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                METRICS.inc("json_errors")
                continue
            for ev in parse_logs_notification(msg, self._clock()):
                yield ev

    async def close(self) -> None:
        self.ws.stop()
