"""Replay recorded normalized events deterministically (tests, backtests, debugging).

Recording format (one JSON object per line) is written by `EventRecorder`: the pydantic dump of each
event. Ticks are synthesized from event time so timers fire exactly as they would live.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any, TextIO

from pydantic import TypeAdapter

from mca.ingest.base import DataSource
from mca.models import Event, Tick

_ADAPTER: TypeAdapter[Event] = TypeAdapter(Event)


def load_event(obj: dict[str, Any]) -> Event:
    """Validate one recorded event dict."""
    return _ADAPTER.validate_python(obj)


def iter_event_files(paths: list[Path]) -> Iterator[Event]:
    for p in paths:
        with p.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    ev = load_event(json.loads(line))
                    if not isinstance(ev, Tick):
                        yield ev


class ReplaySource(DataSource):
    """Yields recorded events in timestamp order with synthetic 1s ticks; then a final drain tick."""

    name = "replay"

    def __init__(self, paths: list[Path], tick_interval_s: float = 1.0, drain_s: float = 3700.0) -> None:
        self.paths = sorted(paths)
        self.tick_interval_s = tick_interval_s
        self.drain_s = drain_s

    async def events(self) -> AsyncIterator[Event]:
        evs = sorted(iter_event_files(self.paths), key=lambda e: e.ts)  # stable sort keeps file order on ties
        next_tick: float | None = None
        last = 0.0
        for ev in evs:
            if next_tick is None:
                next_tick = ev.ts + self.tick_interval_s
            while next_tick <= ev.ts:
                yield Tick(ts=next_tick)
                next_tick += self.tick_interval_s
            last = ev.ts
            yield ev
        if next_tick is not None:
            end = last + self.drain_s  # let all timers (outcome tracking, follow-ups) complete
            while next_tick <= end:
                yield Tick(ts=next_tick)
                next_tick += self.tick_interval_s * 5  # coarser ticks during drain


class EventRecorder:
    """Appends normalized events to daily JSONL files (data/raw/events-YYYYMMDD.jsonl)."""

    def __init__(self, raw_dir: str) -> None:
        self.dir = Path(raw_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self._day = ""
        self._fh: TextIO | None = None

    def write(self, ev: Event) -> None:
        if isinstance(ev, Tick):
            return
        import time

        day = time.strftime("%Y%m%d", time.gmtime(ev.ts))
        if day != self._day or self._fh is None:
            if self._fh:
                self._fh.close()
            self._fh = (self.dir / f"events-{day}.jsonl").open("a", encoding="utf-8")
            self._day = day
        self._fh.write(ev.model_dump_json(exclude_none=True) + "\n")

    def flush(self) -> None:
        if self._fh:
            self._fh.flush()

    def close(self) -> None:
        if self._fh:
            self._fh.close()
            self._fh = None
