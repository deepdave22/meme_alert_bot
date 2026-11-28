"""Merge several DataSources into one bounded queue with dedupe, filtering, ticks and drop metrics."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable

from mca.ingest.base import DataSource
from mca.models import Event, Migrated, Tick, TokenCreated, Trade
from mca.util.logging import get_logger
from mca.util.metrics import METRICS

log = get_logger("merged")


class LRUSet:
    """Bounded set for signature dedupe."""

    def __init__(self, maxsize: int) -> None:
        self.maxsize = maxsize
        self._d: OrderedDict[str, None] = OrderedDict()

    def add(self, key: str) -> bool:
        """Add key; returns False if it was already present."""
        if key in self._d:
            self._d.move_to_end(key)
            return False
        self._d[key] = None
        if len(self._d) > self.maxsize:
            self._d.popitem(last=False)
        return True

    def __len__(self) -> int:
        return len(self._d)


class MergedSource(DataSource):
    """Runs sources concurrently; dedupes; drops trades for mints we don't track (firehose filter).

    Backpressure: the queue is bounded. When full, the event is dropped and `events_dropped` is counted.
    Creates and migrations are never filtered (we log every launch to avoid selection bias).
    """

    name = "merged"

    def __init__(self, sources: list[DataSource], queue_maxsize: int = 20000, dedupe_size: int = 200000,
                 tick_interval_s: float = 1.0, clock: Callable[[], float] | None = None) -> None:
        self.sources = sources
        self.queue: asyncio.Queue[Event] = asyncio.Queue(maxsize=queue_maxsize)
        self.seen = LRUSet(dedupe_size)
        self.active: set[str] = set()
        self.tick_interval_s = tick_interval_s
        self._clock = clock or time.time
        self._tasks: list[asyncio.Task[None]] = []
        self.last_event_ts: dict[str, float] = {}

    async def track(self, mint: str) -> None:
        self.active.add(mint)
        for s in self.sources:
            await s.track(mint)

    async def untrack(self, mint: str) -> None:
        self.active.discard(mint)
        for s in self.sources:
            await s.untrack(mint)

    def _put(self, ev: Event) -> None:
        try:
            self.queue.put_nowait(ev)
        except asyncio.QueueFull:
            METRICS.inc("events_dropped")
            METRICS.inc(f"events_dropped_{ev.kind}")
        METRICS.set("queue_depth", self.queue.qsize())

    def accept(self, ev: Event, source: str) -> bool:
        """Dedupe + filter. Public for tests."""
        if isinstance(ev, TokenCreated):
            if not self.seen.add(f"create:{ev.mint}"):
                METRICS.inc("dedup_creates")
                return False
            self.active.add(ev.mint)  # producer-side so the creator's first buys are not filtered
            METRICS.inc("launches_ingested")
            self.last_event_ts["create"] = ev.ts
        elif isinstance(ev, Trade):
            if ev.mint not in self.active:
                METRICS.inc("trades_untracked")
                return False
            if not self.seen.add(f"trade:{ev.signature}:{ev.trader}:{ev.token_amount}"):
                METRICS.inc("dedup_trades")
                return False
            METRICS.inc("trades_ingested")
        elif isinstance(ev, Migrated):
            if not self.seen.add(f"mig:{ev.mint}"):
                return False
            METRICS.inc("migrations_ingested")
        self.last_event_ts[source] = ev.ts
        return True

    async def _pump(self, src: DataSource) -> None:
        async for ev in src.events():
            if self.accept(ev, src.name):
                self._put(ev)

    async def _ticker(self) -> None:
        while True:
            await asyncio.sleep(self.tick_interval_s)
            self._put(Tick(ts=self._clock()))

    async def events(self) -> AsyncIterator[Event]:
        self._tasks = [asyncio.create_task(self._pump(s), name=f"src:{s.name}") for s in self.sources]
        self._tasks.append(asyncio.create_task(self._ticker(), name="ticker"))
        try:
            while True:
                yield await self.queue.get()
        finally:
            await self.close()

    async def close(self) -> None:
        for s in self.sources:
            await s.close()
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        self._tasks = []
