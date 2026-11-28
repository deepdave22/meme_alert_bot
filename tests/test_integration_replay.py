"""Integration: REAL recorded pump.fun logs -> normalized events -> full pipeline (offline), run twice.

Asserts the DB fills (tokens, trades, snapshots, features, decisions, gate results, labels) and that
replay is deterministic (identical digest of decisions/alerts/paper trades).
"""

from __future__ import annotations

from pathlib import Path

from conftest import load_jsonl
from replay import run_replay

from mca.config import AppConfig
from mca.ingest.solana_logs import parse_logs_notification
from mca.models import Trade


def write_events(tmp: Path) -> Path:
    out = tmp / "events-test.jsonl"
    evs = []
    for m in load_jsonl("solana_logs/logs_sample.jsonl"):
        for ev in parse_logs_notification(m, 0.0):
            ts = float(ev.chain_ts or 0)  # use on-chain time as the event clock
            if isinstance(ev, Trade):
                evs.append(ev.model_copy(update={"ts": ts}))
            else:
                evs.append(ev.model_copy(update={"ts": ts}))
    with out.open("w", encoding="utf-8") as f:
        for ev in evs:
            f.write(ev.model_dump_json(exclude_none=True) + "\n")
    return out


async def test_replay_fills_db_and_is_deterministic(tmp_path: Path, cfg: AppConfig) -> None:
    ev_file = write_events(tmp_path)
    cfg.rules_v0.alert_min_opportunity = 0  # force the alert path so it is exercised end-to-end
    cfg.rules_v0.alert_max_rug_risk = 100
    for g in ("curve", "holders", "clusters", "wash"):
        getattr(cfg.gates, g).enabled = False  # tiny sample: don't reject the only two tokens
    r1 = await run_replay([ev_file], str(tmp_path / "a.sqlite3"), None, cfg)
    r2 = await run_replay([ev_file], str(tmp_path / "b.sqlite3"), None, cfg)
    assert r1["digest"] == r2["digest"]
    c = r1["counts"]
    assert isinstance(c, dict)
    assert c["tokens"] == 2 and c["trades"] > 0 and c["price_snapshots"] > 0
    assert c["feature_snapshots"] > 0 and c["decisions"] > 0 and c["gate_results"] > 0 and c["labels"] > 0
    assert r1["alerts"] >= 1 and r1["paper_trades"] == r1["alerts"]
    assert int(str(r1["messages"])) >= r1["alerts"]  # alerts + follow-ups


async def test_dead_tokens_get_complete_labels(tmp_path: Path, cfg: AppConfig) -> None:
    """A token that stops trading is closed as 'dead'; its 15m/30m labels are complete (price is final)."""
    from conftest import T0, created, trade

    from mca.db.repo import Repo
    from mca.models import Tick
    from mca.pipeline import MemoryNotifier, Pipeline

    repo = Repo.for_path(str(tmp_path / "d.sqlite3"))
    await repo.init()
    p = Pipeline(cfg, repo, MemoryNotifier(), live=False)
    await p.start()
    c = created()
    await p.handle(c)
    for i in range(5):
        await p.handle(trade(c.mint, T0 + 5 + i * 10, f"w{i}", True, 0.5, 1e7, 3e-8 * (1 + i / 10)))
    t = T0 + 60
    while t < T0 + 60 + cfg.tracking.dead_after_minutes * 60 + 30:
        await p.handle(Tick(ts=t))
        t += 5
    labels = await repo.all_labels()
    assert labels and all(lab["complete"] for lab in labels if lab["entry_kind"] == "snap30")
    tok = await repo.get_token(c.mint)
    assert tok and tok["state"] == "CLOSED" and tok["state_reason"] == "dead"
    await repo.close()
