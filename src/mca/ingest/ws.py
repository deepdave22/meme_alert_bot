"""Reconnecting websocket reader: exponential backoff + jitter, idle detection, re-subscribe on connect."""

from __future__ import annotations

import asyncio
import contextlib
import random
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import websockets
from websockets.asyncio.client import ClientConnection

from mca.util.logging import get_logger, redact
from mca.util.metrics import METRICS

log = get_logger("ws")

OnConnect = Callable[[ClientConnection], Awaitable[None]]


class ReconnectingWS:
    """Yields raw text messages forever, reconnecting as needed. Call `stop()` to end."""

    def __init__(self, name: str, url: str, on_connect: OnConnect, base_s: float = 1.0,
                 max_s: float = 60.0, idle_timeout_s: float = 60.0,
                 connect: Callable[..., Any] | None = None) -> None:
        self.name, self.url, self.on_connect = name, url, on_connect
        self.base_s, self.max_s, self.idle_timeout_s = base_s, max_s, idle_timeout_s
        self._connect = connect or websockets.connect
        self._stop = asyncio.Event()
        self.ws: ClientConnection | None = None
        self.connected = False
        self.reconnects = 0

    def stop(self) -> None:
        self._stop.set()

    async def force_disconnect(self) -> None:
        """Close the current socket (used to test reconnect behaviour)."""
        if self.ws is not None:
            await self.ws.close()

    def _backoff(self, attempt: int) -> float:
        return float(min(self.max_s, self.base_s * (2 ** attempt)) * (0.5 + random.random() / 2))

    async def messages(self) -> AsyncIterator[str]:
        attempt = 0
        while not self._stop.is_set():
            try:
                async with self._connect(self.url, max_size=2**24, ping_interval=20, ping_timeout=20,
                                         open_timeout=15, close_timeout=5) as ws:
                    self.ws, self.connected = ws, True
                    log.info("ws_connected", source=self.name, url=redact(self.url))
                    METRICS.set(f"ws_connected_{self.name}", 1)
                    await self.on_connect(ws)
                    attempt = 0
                    while not self._stop.is_set():
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=self.idle_timeout_s)
                        except TimeoutError:
                            METRICS.inc(f"ws_idle_timeouts_{self.name}")
                            log.warning("ws_idle_timeout", source=self.name)
                            break
                        METRICS.inc(f"ws_messages_{self.name}")
                        yield raw if isinstance(raw, str) else raw.decode("utf-8", "replace")
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - any failure => reconnect
                log.warning("ws_error", source=self.name, error=redact(f"{type(e).__name__}: {e}"))
            finally:
                self.ws, self.connected = None, False
                METRICS.set(f"ws_connected_{self.name}", 0)
            if self._stop.is_set():
                break
            self.reconnects += 1
            METRICS.inc(f"ws_reconnects_{self.name}")
            delay = self._backoff(attempt)
            attempt += 1
            log.info("ws_reconnecting", source=self.name, delay_s=round(delay, 2))
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=delay)
