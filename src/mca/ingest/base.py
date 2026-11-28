"""DataSource interface. Implementations: Solana logs (free), PumpPortal (free creates/migrations), replay.

A future Geyser/Helius/paid-PumpPortal implementation only needs to yield the same normalized events.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator

from mca.models import Event


class DataSource(ABC):
    """Yields normalized domain events (`TokenCreated`, `Trade`, `Migrated`, `Tick`)."""

    name: str = "base"

    @abstractmethod
    def events(self) -> AsyncIterator[Event]:
        """Async iterator of normalized events. Must survive disconnects internally."""

    async def track(self, mint: str) -> None:  # noqa: B027 - optional hook
        """Start receiving trades for `mint` (no-op for firehose sources)."""

    async def untrack(self, mint: str) -> None:  # noqa: B027 - optional hook
        """Stop receiving trades for `mint` (no-op for firehose sources)."""

    async def close(self) -> None:  # noqa: B027 - optional hook
        """Release resources / stop background tasks."""
