"""State machine + price-path resampling."""

from __future__ import annotations

import pytest
from conftest import T0, created, trade

from mca.config import TrackingCfg
from mca.models import TokenState
from mca.tracking.subscriptions import SubscriptionManager
from mca.tracking.token_tracker import InvalidTransition, TokenTracker, snapshot_offsets


def test_snapshot_grid() -> None:
    offs = snapshot_offsets(TrackingCfg())
    assert offs[:3] == [0, 5, 10] and 900 in offs and 930 in offs and offs[-1] == 3600
    assert all(b - a == 5 for a, b in zip(offs, offs[1:], strict=False) if b <= 900)


def test_snapshots_use_state_before_each_trade() -> None:
    tr = TokenTracker(TrackingCfg())
    c = created()
    tr.add(c)
    tr.on_trade(trade(c.mint, T0 + 3, "a", True, 1, 1e6, 1e-8))
    tr.on_trade(trade(c.mint, T0 + 12, "b", True, 1, 1e6, 2e-8))
    tr.advance_all(T0 + 16)
    snaps = {s["offset_s"]: s for s in tr.drain_snapshots()}
    assert snaps[0]["price_sol"] is None
    assert snaps[5]["price_sol"] == 1e-8 and snaps[10]["price_sol"] == 1e-8 and snaps[15]["price_sol"] == 2e-8
    assert snaps[10]["unique_buyers"] == 1 and snaps[15]["unique_buyers"] == 2
    rec = tr.get(c.mint)
    assert rec is not None and rec.state == TokenState.OBSERVING


def test_invalid_transition_raises() -> None:
    tr = TokenTracker(TrackingCfg())
    rec = tr.add(created())
    with pytest.raises(InvalidTransition):
        rec.transition(TokenState.ALERTED)


def test_subscription_cap_and_close_reasons() -> None:
    cfg = TrackingCfg(max_tracked_mints=1, dead_after_minutes=1, max_track_minutes=5)
    sm = SubscriptionManager(cfg)
    assert sm.add("a") and not sm.add("b")
    tr = TokenTracker(cfg)
    rec = tr.add(created())
    assert sm.close_reason(rec, T0 + 30) is None
    assert sm.close_reason(rec, T0 + 61) == "dead"
    rec.last_trade_ts = T0 + 299
    assert sm.close_reason(rec, T0 + 300) == "max_age"
