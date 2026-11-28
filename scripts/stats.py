"""Print table counts and launches/hour (p50 over full hours; extrapolated if < 1h of data).

Usage: uv run python scripts/stats.py [--db data/mca.sqlite3]
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
from collections import Counter

from _common import open_repo


async def main(db: str | None) -> None:
    _cfg, repo = await open_repo(db)
    counts = await repo.table_counts()
    print("table counts:")
    for k, v in counts.items():
        print(f"  {k:18s} {v}")
    ts = await repo.created_timestamps()
    if not ts:
        print("no launches yet")
        return
    span_h = (ts[-1] - ts[0]) / 3600
    per_hour = Counter(int(t // 3600) for t in ts)
    full = [c for h, c in per_hour.items() if h not in (int(ts[0] // 3600), int(ts[-1] // 3600))]
    if full:
        print(f"launches/hour p50 = {statistics.median(full):.0f} (over {len(full)} full hours)")
    else:
        print(f"launches/hour ≈ {len(ts) / max(span_h, 1e-9):.0f} (extrapolated from {span_h * 60:.1f} min — "
              "less than one full hour of data)")
    states = Counter(t["state"] for t in await repo.all_tokens())
    print("token states:", dict(states))
    await repo.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--db")
    asyncio.run(main(ap.parse_args().db))
