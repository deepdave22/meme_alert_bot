"""Backtest: replay stored raw events through the pipeline (twice) and assert identical alerts/paper trades.

Prints the paper-trading summary (net of costs) of the replayed run.
Usage: uv run python scripts/backtest.py [--events "data/raw/events-*.jsonl"] [--gates-from data/mca.sqlite3]
"""

from __future__ import annotations

import argparse
import asyncio
import glob
import json
import sys
from pathlib import Path

from _common import ROOT
from replay import run_replay

from mca.config import load_config
from mca.db.repo import Repo
from mca.reports.daily import build_report


async def main(pattern: str, gates_from: str | None) -> int:
    files = sorted(Path(f) for f in glob.glob(pattern))
    if not files:
        print("no event files match", pattern)
        return 1
    out1, out2 = str(ROOT / "data/backtest_a.sqlite3"), str(ROOT / "data/backtest_b.sqlite3")
    r1 = await run_replay(files, out1, gates_from)
    r2 = await run_replay(files, out2, gates_from)
    print(json.dumps({"run1": r1["digest"], "run2": r2["digest"], "alerts": r1["alerts"],
                      "paper_trades": r1["paper_trades"], "decisions": r1["decisions"]}, indent=1))
    cfg = load_config(ROOT / "config.yaml")
    repo = Repo.for_path(out1)
    rep = await build_report(repo, cfg, 0, float("inf"))
    await repo.close()
    print(json.dumps({k: v for k, v in rep.items() if k not in ("rules_calibration",)}, indent=1, default=str))
    print("rules calibration:", json.dumps(rep["rules_calibration"], indent=1))
    if r1["digest"] != r2["digest"]:
        print("NON-DETERMINISTIC: digests differ")
        return 2
    print("DETERMINISTIC: identical alerts, paper trades and decisions across two runs")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--events", default=str(ROOT / "data/raw/events-*.jsonl"))
    ap.add_argument("--gates-from", default=str(ROOT / "data/mca.sqlite3"))
    a = ap.parse_args()
    sys.exit(asyncio.run(main(a.events, a.gates_from if Path(a.gates_from).exists() else None)))
