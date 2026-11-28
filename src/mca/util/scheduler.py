"""Event-time scheduler. Timers fire when the event clock passes them (deterministic in replay)."""

from __future__ import annotations

import heapq
import itertools
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

Job = Callable[[], Awaitable[None]]


@dataclass(order=True)
class _Entry:
    ts: float
    seq: int
    job: Job = field(compare=False)
    name: str = field(compare=False, default="")


class Scheduler:
    """Min-heap of (ts, seq) jobs. `run_due(now)` runs every job with ts <= now in order."""

    def __init__(self) -> None:
        self._heap: list[_Entry] = []
        self._seq = itertools.count()

    def at(self, ts: float, job: Job, name: str = "") -> None:
        heapq.heappush(self._heap, _Entry(ts, next(self._seq), job, name))

    def next_ts(self) -> float | None:
        return self._heap[0].ts if self._heap else None

    async def run_due(self, now: float) -> int:
        n = 0
        while self._heap and self._heap[0].ts <= now:
            e = heapq.heappop(self._heap)
            await e.job()
            n += 1
        return n

    def __len__(self) -> int:
        return len(self._heap)
