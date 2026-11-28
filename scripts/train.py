"""Train + walk-forward validate the ML models; register the run in `model_runs`.

ML alerts are only ever used if this run passes the validation gate AND config model.ml_alerts_enabled=true.
Usage: uv run python scripts/train.py [--db data/mca.sqlite3] [--min-rows 200]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from pathlib import Path

from _common import ROOT, open_repo

from mca.scoring.dataset import build_dataset
from mca.scoring.model import H, ModelBundle
from mca.scoring.validate import validation_gate, walk_forward


async def main(db: str | None, min_rows: int) -> None:
    cfg, repo = await open_repo(db)
    df = await build_dataset(repo)
    df = df[df.get(f"complete_{H}m", False) == True] if len(df) else df  # noqa: E712
    n_tokens = int(df["mint"].nunique()) if len(df) else 0
    print(f"dataset: {len(df)} rows, {n_tokens} labeled tokens")
    if len(df) < min_rows:
        reason = f"not enough data: {len(df)} rows < {min_rows}"
        await repo.add_model_run({"ts": time.time(), "version": "none", "n_rows": len(df), "metrics": {},
                                  "config_hash": cfg.config_hash(), "seed": cfg.model.seed, "validated": False,
                                  "reason": reason, "artifact_path": None})
        print("ML not validated:", reason)
        await repo.close()
        return
    res = walk_forward(df, cfg)
    ok, reason = validation_gate(res, n_tokens, cfg)
    version = time.strftime("v%Y%m%d-%H%M%S")
    model = ModelBundle(cfg.model.quantiles, cfg.model.seed).fit(df)
    art = Path(ROOT / cfg.model.artifacts_dir) / f"{version}.pkl"
    model.save(str(art))
    pooled = res.get("pooled", {})
    metrics = {"pooled": pooled, "folds": res.get("folds", []), "rug_ece": pooled.get("rug_ece"),
               "score_buckets": pooled.get("score_buckets", {})}
    (art.with_suffix(".json")).write_text(json.dumps(metrics, indent=1, default=str), encoding="utf-8")
    await repo.add_model_run({"ts": time.time(), "version": version, "data_from": float(df["ts"].min()),
                              "data_to": float(df["ts"].max()), "n_rows": len(df),
                              "metrics": json.loads(json.dumps(metrics, default=str)),
                              "config_hash": cfg.config_hash(), "seed": cfg.model.seed, "validated": ok,
                              "reason": reason, "artifact_path": str(art)})
    for pol in ("ml", "baseline_all_gated", "baseline_rules_v0"):
        s = pooled.get(f"pnl_{pol}", {})
        print(f"{pol:20s} n={s.get('n')} mean net={s.get('mean_net')} CI=({s.get('ci_low')}, {s.get('ci_high')})")
    print("rug ECE:", pooled.get("rug_ece"), " P90 coverage:", pooled.get("coverage_max_return_q90"))
    print("VALIDATED" if ok else f"ML not validated: {reason}")
    await repo.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--db")
    ap.add_argument("--min-rows", type=int, default=200)
    a = ap.parse_args()
    asyncio.run(main(a.db, a.min_rows))
