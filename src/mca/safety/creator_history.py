"""Creator reputation from our own DB (prior launches, rugs, lifespan) + the blocklist."""

from __future__ import annotations

from dataclasses import dataclass

from mca.db.repo import Repo


@dataclass
class CreatorStats:
    prior_launches: int
    prior_labeled: int
    prior_rugs: int
    rug_rate: float | None
    avg_lifespan_min: float | None
    blocked_reason: str | None


async def creator_stats(repo: Repo, creator: str, before_ts: float) -> CreatorStats:
    """Stats over the creator's launches strictly before `before_ts` (no look-ahead)."""
    prior = await repo.tokens_by_creator(creator, before_ts) if creator else []
    labels = {str(r["mint"]): r for r in await _rug_labels(repo, [p["mint"] for p in prior], before_ts)}
    rugs = sum(1 for r in labels.values() if r["rugged"])
    lifespans = [((p["closed_ts"] or p["state_ts"] or p["created_ts"]) - p["created_ts"]) / 60
                 for p in prior if p.get("closed_ts") and p["closed_ts"] < before_ts]
    return CreatorStats(
        prior_launches=len(prior),
        prior_labeled=len(labels),
        prior_rugs=rugs,
        rug_rate=(rugs / len(labels)) if labels else None,
        avg_lifespan_min=(sum(lifespans) / len(lifespans)) if lifespans else None,
        blocked_reason=await repo.is_blocked(creator),
    )


async def _rug_labels(repo: Repo, mints: list[str], before_ts: float) -> list[dict[str, object]]:
    if not mints:
        return []
    out: dict[str, dict[str, object]] = {}
    for r in await repo.labels_for(mints):
        # only labels whose outcome window ended before the decision time (no leakage)
        if r["entry_ts"] + r["horizon_min"] * 60 <= before_ts:
            prev = out.get(r["mint"])
            if prev is None or r["horizon_min"] > prev["horizon_min"]:
                out[r["mint"]] = r
    return list(out.values())
