"""Per-token state machine and price-path recorder.

States: NEW -> OBSERVING -> SCORED -> (ALERTED | IGNORED | REJECTED) -> TRACKING_OUTCOME -> CLOSED.
All timing uses event time, so live and replay behave identically.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from mca.config import TrackingCfg
from mca.ingest import pump_decoder as pd
from mca.models import TokenCreated, TokenState, Trade

DEFAULT_SUPPLY = float(pd.TOKEN_TOTAL_SUPPLY)

_ALLOWED: dict[TokenState, set[TokenState]] = {
    TokenState.NEW: {TokenState.OBSERVING, TokenState.CLOSED, TokenState.IGNORED},
    TokenState.OBSERVING: {TokenState.SCORED, TokenState.REJECTED, TokenState.IGNORED, TokenState.CLOSED},
    TokenState.SCORED: {TokenState.SCORED, TokenState.ALERTED, TokenState.IGNORED, TokenState.REJECTED,
                        TokenState.CLOSED},
    TokenState.ALERTED: {TokenState.TRACKING_OUTCOME, TokenState.CLOSED},
    TokenState.IGNORED: {TokenState.TRACKING_OUTCOME, TokenState.CLOSED},
    TokenState.REJECTED: {TokenState.TRACKING_OUTCOME, TokenState.CLOSED},
    TokenState.TRACKING_OUTCOME: {TokenState.CLOSED},
    TokenState.CLOSED: set(),
}


class InvalidTransition(Exception):
    pass


def snapshot_offsets(cfg: TrackingCfg) -> list[int]:
    """Resampling grid: every 5s until `snapshot_5s_until_s`, then every 30s until `snapshot_30s_until_s`."""
    offs = list(range(0, cfg.snapshot_5s_until_s + 1, 5))
    offs += list(range(cfg.snapshot_5s_until_s + 30, cfg.snapshot_30s_until_s + 1, 30))
    return offs


@dataclass
class TokenRecord:
    """In-memory state for one tracked mint."""

    created: TokenCreated
    state: TokenState = TokenState.NEW
    state_reason: str = ""
    supply: float = DEFAULT_SUPPLY
    trades: list[Trade] = field(default_factory=list)
    holdings: dict[str, float] = field(default_factory=lambda: defaultdict(float))
    bought: dict[str, float] = field(default_factory=lambda: defaultdict(float))  # tokens bought per wallet
    sold: dict[str, float] = field(default_factory=lambda: defaultdict(float))
    buyers: set[str] = field(default_factory=set)
    sellers: set[str] = field(default_factory=set)
    buys: int = 0
    sells: int = 0
    cum_volume_sol: float = 0.0
    net_sol_flow: float = 0.0
    last_price: float | None = None
    last_r_tokens: float | None = None
    last_trade_ts: float | None = None
    first_slot: int | None = None
    migrated_ts: float | None = None
    snap_idx: int = 0
    snapshots: list[dict[str, Any]] = field(default_factory=list)
    alert_id: int | None = None
    alert_ts: float | None = None
    gates_done: bool = False
    gate_results: list[Any] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def mint(self) -> str:
        return self.created.mint

    @property
    def created_ts(self) -> float:
        return self.created.ts

    @property
    def creator(self) -> str:
        return self.created.creator

    def age(self, now: float) -> float:
        return now - self.created_ts

    def transition(self, new: TokenState, reason: str = "") -> None:
        if new not in _ALLOWED[self.state]:
            raise InvalidTransition(f"{self.mint}: {self.state} -> {new}")
        self.state, self.state_reason = new, reason

    def apply_trade(self, t: Trade) -> None:
        """Update aggregates from a trade (trades must arrive in time order)."""
        self.trades.append(t)
        if t.slot is not None and (self.first_slot is None or t.slot < self.first_slot):
            self.first_slot = t.slot
        if t.is_buy:
            self.buys += 1
            self.buyers.add(t.trader)
            self.holdings[t.trader] += t.token_amount
            self.bought[t.trader] += t.token_amount
            self.net_sol_flow += t.sol_amount
        else:
            self.sells += 1
            self.sellers.add(t.trader)
            self.holdings[t.trader] -= t.token_amount
            self.sold[t.trader] += t.token_amount
            self.net_sol_flow -= t.sol_amount
        self.cum_volume_sol += t.sol_amount
        self.last_price = t.price_sol
        self.last_r_tokens = t.r_tokens
        self.last_trade_ts = t.ts
        if self.state == TokenState.NEW:
            self.state = TokenState.OBSERVING

    def snapshot_row(self, offset_s: int, ts: float, had_trade: bool) -> dict[str, Any]:
        price = self.last_price
        return {
            "mint": self.mint, "offset_s": offset_s, "ts": ts, "price_sol": price,
            "mcap_sol": price * self.supply if price is not None else None,
            "curve_progress": pd.curve_progress_pct(int(self.last_r_tokens * 10**pd.TOKEN_DECIMALS))
            if self.last_r_tokens is not None else None,
            "cum_volume_sol": self.cum_volume_sol, "buys": self.buys, "sells": self.sells,
            "unique_buyers": len(self.buyers), "unique_sellers": len(self.sellers), "has_trade": had_trade,
        }


class TokenTracker:
    """Holds TokenRecords; advances price-path snapshots on event time."""

    def __init__(self, cfg: TrackingCfg) -> None:
        self.cfg = cfg
        self.records: dict[str, TokenRecord] = {}
        self.offsets = snapshot_offsets(cfg)
        self.pending_snapshots: list[dict[str, Any]] = []

    def add(self, ev: TokenCreated) -> TokenRecord:
        rec = TokenRecord(created=ev)
        self.records[ev.mint] = rec
        return rec

    def get(self, mint: str) -> TokenRecord | None:
        return self.records.get(mint)

    def on_trade(self, t: Trade) -> TokenRecord | None:
        rec = self.records.get(t.mint)
        if rec is None or rec.state == TokenState.CLOSED:
            return None
        self.advance_one(rec, t.ts)  # snapshots strictly before this trade use the prior state
        rec.apply_trade(t)
        return rec

    def advance_one(self, rec: TokenRecord, now: float) -> None:
        """Emit all grid snapshots whose time is < now (strict, so a trade at exactly t belongs after)."""
        while rec.snap_idx < len(self.offsets):
            off = self.offsets[rec.snap_idx]
            ts = rec.created_ts + off
            if ts >= now:
                break
            n_prev = rec.extra.get("_snap_trade_count", 0)
            row = rec.snapshot_row(off, ts, had_trade=len(rec.trades) > n_prev)
            rec.extra["_snap_trade_count"] = len(rec.trades)
            rec.snapshots.append(row)
            self.pending_snapshots.append(row)
            rec.snap_idx += 1

    def advance_all(self, now: float) -> None:
        for rec in self.records.values():
            if rec.state != TokenState.CLOSED:
                self.advance_one(rec, now)

    def drain_snapshots(self) -> list[dict[str, Any]]:
        out, self.pending_snapshots = self.pending_snapshots, []
        return out

    def remove(self, mint: str) -> None:
        self.records.pop(mint, None)
