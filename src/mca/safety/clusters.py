"""Insider / bundle / sniper heuristics computed from the trade stream (free).

- Snipers: wallets whose first buy landed within `early_slots` slots of the token's first slot
  (the creation slot when the create+buy bundle is seen). Same-slot buyers = bundled launch.
- insider_supply_pct: % of total supply currently held by creator + snipers.
- Funding-source clustering needs extra RPC calls per wallet (getSignaturesForAddress + getTransaction)
  and is behind `gates.clusters.funding_check_enabled` (OFF by default; not implemented beyond the flag
  because the free public RPC rate limits make it impractical at launch rate).
"""

from __future__ import annotations

from dataclasses import dataclass

from mca.tracking.token_tracker import TokenRecord


@dataclass
class ClusterStats:
    sniper_wallets: list[str]
    same_slot_buyers: int
    sniper_count: int
    insider_supply_pct: float
    sniper_supply_pct: float
    creator_pct: float


def cluster_stats(rec: TokenRecord, early_slots: int, upto_ts: float) -> ClusterStats:
    """Compute insider stats using trades with ts <= upto_ts."""
    base_slot = rec.created.slot or rec.first_slot
    first_buy_slot: dict[str, int] = {}
    holdings: dict[str, float] = {}
    for t in rec.trades:
        if t.ts > upto_ts:
            break
        holdings[t.trader] = holdings.get(t.trader, 0.0) + (t.token_amount if t.is_buy else -t.token_amount)
        if t.is_buy and t.slot is not None and t.trader not in first_buy_slot:
            first_buy_slot[t.trader] = t.slot
    snipers: list[str] = []
    same_slot = 0
    if base_slot is not None:
        for w, s in first_buy_slot.items():
            if w == rec.creator:
                continue
            if s - base_slot <= early_slots:
                snipers.append(w)
            if s == base_slot:
                same_slot += 1
    supply = rec.supply or 1.0
    sniper_tokens = sum(max(holdings.get(w, 0.0), 0.0) for w in snipers)
    creator_tokens = max(holdings.get(rec.creator, 0.0), 0.0)
    return ClusterStats(
        sniper_wallets=sorted(snipers), same_slot_buyers=same_slot, sniper_count=len(snipers),
        insider_supply_pct=100 * (sniper_tokens + creator_tokens) / supply,
        sniper_supply_pct=100 * sniper_tokens / supply, creator_pct=100 * creator_tokens / supply,
    )
