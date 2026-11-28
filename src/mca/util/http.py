"""Shared resilient HTTP: timeout, retries (tenacity), rate limiting and a circuit breaker."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_exponential_jitter

from mca.util.metrics import METRICS


class CircuitOpen(Exception):
    """Raised when the breaker is open; callers must degrade gracefully."""


class CircuitBreaker:
    """Opens after N consecutive failures; half-opens after `reset_s`."""

    def __init__(self, name: str, fail_threshold: int = 5, reset_s: float = 60) -> None:
        self.name, self.fail_threshold, self.reset_s = name, fail_threshold, reset_s
        self.failures = 0
        self.opened_at: float | None = None

    def allow(self) -> bool:
        if self.opened_at is None:
            return True
        return time.monotonic() - self.opened_at >= self.reset_s  # half-open probe

    def success(self) -> None:
        self.failures, self.opened_at = 0, None

    def failure(self) -> None:
        self.failures += 1
        if self.failures >= self.fail_threshold:
            if self.opened_at is None:
                METRICS.inc(f"breaker_open_{self.name}")
            self.opened_at = time.monotonic()


class RateLimiter:
    """Minimum-interval limiter (adequate for free-tier APIs)."""

    def __init__(self, min_interval_s: float) -> None:
        self.min_interval_s = min_interval_s
        self._last = 0.0
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self._lock:
            delay = self._last + self.min_interval_s - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            self._last = time.monotonic()


class RetryableHTTP(Exception):
    """5xx / 429 / transport error: worth retrying."""


class ResilientClient:
    """httpx.AsyncClient wrapper with per-service limiter + breaker + retries."""

    def __init__(self, name: str, timeout_s: float, min_interval_s: float = 0.0, attempts: int = 3,
                 fail_threshold: int = 5, reset_s: float = 60,
                 client: httpx.AsyncClient | None = None) -> None:
        self.name = name
        self.client = client or httpx.AsyncClient(
            timeout=timeout_s, follow_redirects=True, headers={"User-Agent": "mca-alerts/0.1"})
        self.limiter = RateLimiter(min_interval_s)
        self.breaker = CircuitBreaker(name, fail_threshold, reset_s)
        self.attempts = attempts

    async def request_json(self, method: str, url: str, **kw: Any) -> Any:
        """Do a request and return parsed JSON. Raises CircuitOpen / httpx errors after retries."""
        if not self.breaker.allow():
            raise CircuitOpen(self.name)
        data: Any = None
        try:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(self.attempts),
                wait=wait_exponential_jitter(initial=0.5, max=8),
                retry=retry_if_exception_type(RetryableHTTP),
                reraise=True,
            ):
                with attempt:
                    data = await self._once(method, url, **kw)
        except Exception:
            self.breaker.failure()
            raise
        self.breaker.success()
        return data

    async def _once(self, method: str, url: str, **kw: Any) -> Any:
        await self.limiter.wait()
        t0 = time.perf_counter()
        try:
            r = await self.client.request(method, url, **kw)
        except httpx.TransportError as e:
            METRICS.inc(f"http_error_{self.name}")
            raise RetryableHTTP(type(e).__name__) from e
        finally:
            METRICS.observe(f"http_ms_{self.name}", (time.perf_counter() - t0) * 1000)
        if r.status_code == 429 or r.status_code >= 500:
            METRICS.inc(f"http_error_{self.name}")
            ra = r.headers.get("retry-after")
            if ra and ra.isdigit():
                await asyncio.sleep(min(float(ra), 10))
            raise RetryableHTTP(f"HTTP {r.status_code}")
        r.raise_for_status()
        return r.json()

    async def aclose(self) -> None:
        await self.client.aclose()
