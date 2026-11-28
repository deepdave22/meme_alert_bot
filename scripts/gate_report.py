"""Gate report: % of launches rejected per gate, top rejection reasons, degraded rates, latency.

Usage: uv run python scripts/gate_report.py [--db data/mca.sqlite3]
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
from collections import Counter, defaultdict

from _common import open_repo


async def main(db: str | None) -> None:
    _cfg, repo = await open_repo(db)
    rows = await repo.all_gate_results()
    if not rows:
        print("no gate results yet")
        return
    gated = {r["mint"] for r in rows}
    rejected_by: Counter[str] = Counter()
    reasons: Counter[str] = Counter()
    degraded: Counter[str] = Counter()
    ran: Counter[str] = Counter()
    lat: dict[str, list[float]] = defaultdict(list)
    per_mint_total: dict[str, float] = defaultdict(float)
    for r in rows:
        ran[r["gate"]] += 1
        lat[r["gate"]].append(r["latency_ms"] or 0)
        per_mint_total[r["mint"]] += r["latency_ms"] or 0
        if not r["passed"]:
            rejected_by[r["gate"]] += 1
            reasons[f"{r['gate']}:{r['reason_code']}"] += 1
        if r["degraded"]:
            degraded[f"{r['gate']}:{r['reason_code']}"] += 1
    n = len(gated)
    print(f"tokens through gates: {n}; rejected: {sum(rejected_by.values())} "
          f"({100 * sum(rejected_by.values()) / n:.1f}%)")
    print("\nrejection % of gated launches, by gate:")
    for g, c in rejected_by.most_common():
        print(f"  {g:12s} {c:5d}  {100 * c / n:5.1f}%   (ran {ran[g]})")
    print("\ntop rejection reasons:")
    for k, c in reasons.most_common(10):
        print(f"  {k:40s} {c}")
    print("\ndegraded (data unavailable, passed by default):")
    for k, c in degraded.most_common(10):
        print(f"  {k:40s} {c}")
    print("\nlatency ms (p50 / p95):")
    for g, xs in lat.items():
        xs.sort()
        print(f"  {g:12s} {statistics.median(xs):8.1f} / {xs[int(0.95 * (len(xs) - 1))]:8.1f}")
    tot = sorted(per_mint_total.values())
    print(f"  {'PIPELINE':12s} {statistics.median(tot):8.1f} / {tot[int(0.95 * (len(tot) - 1))]:8.1f}  (budget 3000)")
    await repo.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--db")
    asyncio.run(main(ap.parse_args().db))
