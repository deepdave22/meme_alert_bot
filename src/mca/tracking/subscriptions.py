"""Tracked-mint set with caps, max age and dead-token detection.

With the free firehose source "subscribing" just means "keep this mint's trades". With a per-mint
source (e.g. paid PumpPortal) the same calls translate to subscribe/unsubscribe messages.
"""

from __future__ import annotations

from mca.config import TrackingCfg
from mca.tracking.token_tracker import TokenRecord


class SubscriptionManager:
    """Decides which mints are tracked and when tracking stops."""

    def __init__(self, cfg: TrackingCfg) -> None:
        self.cfg = cfg
        self.active: set[str] = set()

    def can_add(self) -> bool:
        return len(self.active) < self.cfg.max_tracked_mints

    def add(self, mint: str) -> bool:
        if not self.can_add():
            return False
        self.active.add(mint)
        return True

    def remove(self, mint: str) -> None:
        self.active.discard(mint)

    def close_reason(self, rec: TokenRecord, now: float) -> str | None:
        """Why tracking should end now, or None to keep going."""
        if rec.age(now) >= self.cfg.max_track_minutes * 60:
            return "max_age"
        last = rec.last_trade_ts or rec.created_ts
        if now - last >= self.cfg.dead_after_minutes * 60:
            return "dead"
        return None
