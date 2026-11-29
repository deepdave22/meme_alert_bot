"""Restart recovery: a crashed/killed process leaves tokens non-terminal and paper trades OPEN.

On the next start `Pipeline.recover_orphans()` must finish them from stored trades only:
settle exactly when the whole window was observed, VOID (never guess) when it overlaps the downtime.
Real bug (2026-11-28): alerts 3-5 and 9-10 stayed OPEN forever after container restarts.
"""

from __future__ import annotations

from pathlib import Path

from conftest import T0, created, trade

from mca.config import AppConfig
from mca.db.repo import Repo
from mca.models import TokenState
from mca.pipeline import MemoryNotifier, Pipeline


async def _seed_alert(repo: Repo, mint: str, signal_ts: float) -> int:
    aid = await repo.add_alert({"mint": mint, "ts": signal_ts, "offset_s": 60, "mode": "RULES",
                                "opportunity": 50.0, "rug_risk": 10.0, "confidence": "LOW",
                                "entry_price": 3e-8, "payload": {}})
    assert aid is not None
    await repo.add_paper_trade({"alert_id": aid, "mint": mint, "signal_ts": signal_ts, "status": "OPEN"})
    await repo.set_token_state(mint, TokenState.ALERTED, signal_ts, "alert", decision_ts=signal_ts)
    return aid


async def test_recover_orphans_settles_or_voids(tmp_path: Path, cfg: AppConfig) -> None:
    repo = Repo.for_path(str(tmp_path / "r.sqlite3"))
    await repo.init()
    done, gap, plain = (f"{c}" * 40 + "pump" for c in "ABC")
    for m in (done, gap, plain):
        await repo.upsert_token(created(m))
    # `done`: price rises 3%/10s for 20 min => TP hit well inside its window; the process lived past it.
    await repo.add_trades([trade(done, T0 + 5 + 10 * i, f"w{i}", True, 0.2, 6e6, 3e-8 * (1 + 0.03 * i))
                           for i in range(120)])
    # `gap`: alerted at T0+15m; window (10m time stop) ends after the last stored trade => VOID.
    await repo.add_trades([trade(gap, T0 + 5 + 10 * i, f"g{i}", True, 0.2, 6e6, 3e-8) for i in range(100)])
    # `plain`: tracked but never alerted => just labeled + closed.
    await repo.add_trades([trade(plain, T0 + 5 + 10 * i, f"p{i}", True, 0.2, 6e6, 3e-8) for i in range(30)])
    await repo.set_token_state(plain, TokenState.SCORED, T0 + 60, "ignored_low_score")
    await _seed_alert(repo, done, T0 + 60)
    await _seed_alert(repo, gap, T0 + 15 * 60)

    p = Pipeline(cfg, repo, MemoryNotifier(), live=False)
    await p.start()
    out = await p.recover_orphans()

    assert out["tokens"] == 3 and out["paper_settled"] == 1 and out["paper_void"] == 1
    papers = {pt["mint"]: pt for pt in await repo.paper_trades()}
    assert papers[done]["status"] == "CLOSED" and papers[done]["exit_reason"] == "TP"
    assert papers[gap]["status"] == "VOID" and papers[gap]["exit_reason"] == "restart_gap"
    assert papers[gap]["net_return"] is None  # never a guessed PnL
    for m in (done, gap, plain):
        tok = await repo.get_token(m)
        assert tok and tok["state"] == "CLOSED" and tok["state_reason"] == "restart"
    labels = await repo.labels_for([done, gap, plain])
    assert {lab["mint"] for lab in labels} == {done, gap, plain}
    assert not p.tracker.records  # nothing left half-tracked
    assert (await p.recover_orphans())["tokens"] == 0  # idempotent
    await repo.close()


async def test_recover_uses_first_downtime_not_latest_trade(tmp_path: Path, cfg: AppConfig) -> None:
    """Token tracked by an old process that died; a later session recorded other mints' trades.

    Its data ends at the first global silence after launch, so its paper trade is VOID, not a fake
    TIME exit at a stale price (the multi-restart case of 2026-11-28).
    """
    repo = Repo.for_path(str(tmp_path / "g.sqlite3"))
    await repo.init()
    old, other = "D" * 40 + "pump", "E" * 40 + "pump"
    for m in (old, other):
        await repo.upsert_token(created(m))
    await repo.add_trades([trade(old, T0 + 5 + 2 * i, f"o{i}", True, 0.2, 6e6, 3e-8) for i in range(60)])
    # process down from ~T0+125 to T0+2h; a new session then records another mint for a while
    later = T0 + 7200
    await repo.add_trades([trade(other, later + 2 * i, f"x{i}", True, 0.2, 6e6, 3e-8) for i in range(600)])
    await repo.set_token_state(other, TokenState.CLOSED, later + 1200, "dead", closed_ts=later + 1200)
    await _seed_alert(repo, old, T0 + 60)

    p = Pipeline(cfg, repo, MemoryNotifier(), live=False)
    await p.start()
    out = await p.recover_orphans()
    assert out["paper_void"] == 1 and out["paper_settled"] == 0
    pt = (await repo.paper_trades())[0]
    assert pt["status"] == "VOID" and pt["exit_reason"] == "restart_gap"
    labels = await repo.labels_for([old])
    assert labels and not any(lab["complete"] for lab in labels if lab["horizon_min"] >= 5)
    await repo.close()
