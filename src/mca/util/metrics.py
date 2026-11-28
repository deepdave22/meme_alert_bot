"""Tiny in-process metrics registry + plain-text /metrics endpoint (Prometheus-like)."""

from __future__ import annotations

import asyncio
import time
from collections import defaultdict, deque
from typing import Any


class Metrics:
    """Counters, gauges and latency samples."""

    def __init__(self) -> None:
        self.started = time.time()
        self.counters: dict[str, float] = defaultdict(float)
        self.gauges: dict[str, float] = {}
        self.samples: dict[str, deque[float]] = defaultdict(lambda: deque(maxlen=2000))

    def inc(self, name: str, n: float = 1) -> None:
        self.counters[name] += n

    def set(self, name: str, v: float) -> None:
        self.gauges[name] = v

    def observe(self, name: str, v: float) -> None:
        self.samples[name].append(v)

    def quantile(self, name: str, q: float) -> float | None:
        xs = sorted(self.samples.get(name, ()))
        if not xs:
            return None
        return xs[min(len(xs) - 1, int(q * (len(xs) - 1) + 0.5))]

    def snapshot(self) -> dict[str, Any]:
        out: dict[str, Any] = {"uptime_s": round(time.time() - self.started, 1)}
        out.update(dict(sorted(self.counters.items())))
        out.update(dict(sorted(self.gauges.items())))
        for k in sorted(self.samples):
            out[f"{k}_p50"] = self.quantile(k, 0.5)
            out[f"{k}_p95"] = self.quantile(k, 0.95)
        return out

    def render(self) -> str:
        return "".join(f"mca_{k} {v}\n" for k, v in self.snapshot().items() if v is not None)


METRICS = Metrics()


async def serve_metrics(port: int, metrics: Metrics = METRICS) -> asyncio.Server:
    """Serve GET /metrics (and anything else -> 'ok') using only asyncio."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            req = await asyncio.wait_for(reader.readline(), 5)
            parts = req.split()
            path = parts[1].decode() if len(parts) > 1 else "/"
            body = metrics.render() if path.startswith("/metrics") else "ok\n"
            writer.write(
                f"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: {len(body.encode())}\r\n"
                f"Connection: close\r\n\r\n{body}".encode()
            )
            await writer.drain()
        except Exception:  # noqa: BLE001 - never crash on a bad request
            pass
        finally:
            writer.close()

    return await asyncio.start_server(handle, "0.0.0.0", port)
