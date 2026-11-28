"""MergedSource dedupe/filter/backpressure + ReconnectingWS reconnect & re-subscribe (local server)."""

from __future__ import annotations

import asyncio
import json

import websockets
from conftest import T0, created, trade

from mca.ingest.merged import MergedSource
from mca.ingest.ws import ReconnectingWS
from mca.models import Tick
from mca.util.metrics import METRICS


def test_merged_dedupe_and_filter() -> None:
    m = MergedSource([], queue_maxsize=10)
    c = created()
    assert m.accept(c, "a") is True
    assert m.accept(c, "b") is False  # same mint from second source
    t = trade(c.mint, T0 + 1, "W1", True, 1.0, 1e6, 3e-8)
    assert m.accept(t, "a") is True
    assert m.accept(t, "a") is False  # duplicate signature
    other = trade("OtherMint", T0 + 1, "W1", True, 1.0, 1e6, 3e-8)
    assert m.accept(other, "a") is False  # untracked mint filtered


def test_backpressure_drops_are_counted() -> None:
    m = MergedSource([], queue_maxsize=2)
    before = METRICS.counters.get("events_dropped", 0)
    for i in range(5):
        m._put(Tick(ts=float(i)))
    assert m.queue.qsize() == 2
    assert METRICS.counters["events_dropped"] - before == 3


async def test_reconnect_and_resubscribe() -> None:
    connects: list[int] = []
    subscribed: list[str] = []

    async def handler(ws: websockets.asyncio.server.ServerConnection) -> None:
        connects.append(1)
        msg = await ws.recv()
        subscribed.append(json.loads(msg)["method"])
        await ws.send(json.dumps({"n": len(connects)}))
        if len(connects) == 1:
            await ws.close()  # forced disconnect after first message
            return
        await asyncio.sleep(5)

    async with websockets.serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]

        async def on_connect(ws: object) -> None:
            await ws.send(json.dumps({"method": "subscribeNewToken"}))  # type: ignore[attr-defined]

        rws = ReconnectingWS("test", f"ws://127.0.0.1:{port}", on_connect, base_s=0.05, max_s=0.1,
                             idle_timeout_s=3)
        got = []
        async for raw in rws.messages():
            got.append(json.loads(raw)["n"])
            if len(got) == 2:
                rws.stop()
                break
    assert got == [1, 2]
    assert rws.reconnects == 1
    assert subscribed == ["subscribeNewToken", "subscribeNewToken"]  # re-subscribed after reconnect
