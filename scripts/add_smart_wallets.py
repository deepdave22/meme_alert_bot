"""Maintain the `smart_wallets` table (starts EMPTY by design).

Sources:
  --add <addr> [...]         manual
  --from-feedback            early buyers (first 30s) of alerts you marked 👍
  --from-history             wallets that were early buyers (<=30s) in >= --min-tokens labeled tokens with
                             median 15m max return >= --min-median (from YOUR OWN data, no look-ahead into
                             future alerts: only labels already complete)
Usage: uv run python scripts/add_smart_wallets.py --from-history --min-tokens 5 --min-median 0.5
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
from collections import defaultdict

from _common import open_repo


async def main(a: argparse.Namespace) -> None:
    _cfg, repo = await open_repo(a.db)
    added = 0
    for addr in a.add or []:
        await repo.add_smart_wallet(addr, "manual")
        added += 1
    if a.from_feedback:
        for fb in await repo.all_feedback():
            if fb["kind"] != "good" or not fb["mint"]:
                continue
            tok = await repo.get_token(fb["mint"])
            for t in await repo.trades_for_mint(fb["mint"]):
                if tok and t["is_buy"] and t["ts"] <= tok["created_ts"] + 30 and t["trader"] != tok["creator"]:
                    await repo.add_smart_wallet(t["trader"], "feedback", f"early buyer of {fb['mint']}")
                    added += 1
    if a.from_history:
        labels = {lab["mint"]: lab for lab in await repo.all_labels()
                  if lab["entry_kind"] == "snap30" and lab["horizon_min"] == 15 and lab["complete"]}
        perf: dict[str, list[float]] = defaultdict(list)
        for mint, lab in labels.items():
            tok = await repo.get_token(mint)
            if not tok:
                continue
            early = {t["trader"] for t in await repo.trades_for_mint(mint)
                     if t["is_buy"] and t["ts"] <= tok["created_ts"] + 30 and t["trader"] != tok["creator"]}
            for w in early:
                perf[w].append(float(lab["max_return"]))
        for w, xs in perf.items():
            if len(xs) >= a.min_tokens and statistics.median(xs) >= a.min_median:
                await repo.add_smart_wallet(w, "historical", f"n={len(xs)} median={statistics.median(xs):.2f}")
                added += 1
    print(f"added/updated {added}; total smart wallets = {len(await repo.smart_wallets())}")
    await repo.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--db")
    ap.add_argument("--add", nargs="*")
    ap.add_argument("--from-feedback", action="store_true")
    ap.add_argument("--from-history", action="store_true")
    ap.add_argument("--min-tokens", type=int, default=5)
    ap.add_argument("--min-median", type=float, default=0.5)
    asyncio.run(main(ap.parse_args()))
