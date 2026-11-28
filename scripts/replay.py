"""Replay recorded events through the SAME pipeline, deterministically, into a fresh DB.

Network gates (authority/RugCheck/metadata) are not called: their results are taken from the DB of the
live run (--gates-from), so the replay reproduces the live decisions. Without --gates-from they degrade.

Usage:
  uv run python scripts/replay.py data/raw/events-*.jsonl --out data/replay.sqlite3 [--gates-from data/mca.sqlite3]
Prints a digest of alerts + paper trades; running twice gives the identical digest.
"""

from __future__ import annotations

import argparse
import asyncio
import glob
import hashlib
import json
from pathlib import Path

from _common import ROOT  # noqa: F401  (sets sys.path)

from mca.config import AppConfig, load_config
from mca.db.repo import Repo
from mca.ingest.replay import ReplaySource
from mca.pipeline import MemoryNotifier, Pipeline


async def run_replay(files: list[Path], out_db: str, gates_from: str | None, cfg: AppConfig | None = None,
                     ) -> dict[str, object]:
    cfg = cfg or load_config(ROOT / "config.yaml")
    if out_db != ":memory:":
        Path(out_db).unlink(missing_ok=True)
    repo = Repo.for_path(out_db)
    await repo.init()
    src_repo = Repo.for_path(gates_from) if gates_from else None
    notifier = MemoryNotifier()
    p = Pipeline(cfg, repo, notifier, live=False, offline_gates_from=src_repo)
    await p.start()
    await p.run(ReplaySource(files, cfg.ingest.tick_interval_s))
    await p.shutdown()
    alerts = [{k: a[k] for k in ("mint", "ts", "offset_s", "opportunity", "rug_risk")}
              for a in await repo.alerts_between(0, float("inf"))]
    papers = [{k: x[k] for k in ("mint", "signal_ts", "status", "exit_reason", "net_return")}
              for x in await repo.paper_trades()]
    decisions = [{k: d[k] for k in ("mint", "offset_s", "opportunity", "rug_risk", "should_alert")}
                 for d in await repo.all_decisions()]
    digest = hashlib.sha256(json.dumps([alerts, papers, decisions], sort_keys=True, default=str).encode()).hexdigest()
    counts = await repo.table_counts()
    await repo.close()
    if src_repo:
        await src_repo.close()
    return {"digest": digest[:16], "alerts": len(alerts), "paper_trades": len(papers), "decisions": len(decisions),
            "messages": len(notifier.messages), "counts": counts}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+")
    ap.add_argument("--out", default="data/replay.sqlite3")
    ap.add_argument("--gates-from", default=None)
    a = ap.parse_args()
    files = sorted({Path(f) for pat in a.files for f in glob.glob(pat)})
    res = asyncio.run(run_replay(files, a.out, a.gates_from))
    print(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
