"""Shared test helpers. Fixtures under tests/fixtures/ are REAL recorded payloads (see README there)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from mca.config import AppConfig, load_config
from mca.db.repo import Repo
from mca.models import TokenCreated, Trade
from mca.tracking.token_tracker import TokenRecord

ROOT = Path(__file__).resolve().parent.parent
FIX = ROOT / "tests" / "fixtures"


def load_json(rel: str) -> Any:
    return json.loads((FIX / rel).read_text(encoding="utf-8"))


def load_jsonl(rel: str) -> list[Any]:
    return [json.loads(line) for line in (FIX / rel).read_text(encoding="utf-8").splitlines() if line.strip()]


@pytest.fixture
def cfg() -> AppConfig:
    return load_config(ROOT / "config.yaml")


@pytest.fixture
async def repo(tmp_path: Path) -> AsyncIterator[Repo]:
    r = Repo.for_path(str(tmp_path / "t.sqlite3"))
    await r.init()
    yield r
    await r.close()


T0 = 1_800_000_000.0
CREATOR = "Creator1111111111111111111111111111111111111"


def created(mint: str = "MintA111111111111111111111111111111111111pump", ts: float = T0, slot: int = 100,
            creator: str = CREATOR, **kw: Any) -> TokenCreated:
    return TokenCreated(ts=ts, mint=mint, name=kw.pop("name", "Alpha"), symbol=kw.pop("symbol", "ALP"),
                        creator=creator, bonding_curve="Curve1", signature="sigc", slot=slot, **kw)


_n = 0


def trade(mint: str, ts: float, trader: str, is_buy: bool, sol: float, tokens: float, price: float,
          slot: int | None = 101, v_sol: float = 30.0) -> Trade:
    global _n
    _n += 1
    return Trade(ts=ts, mint=mint, signature=f"sig{_n}:0", slot=slot, trader=trader, is_buy=is_buy,
                 sol_amount=sol, token_amount=tokens, v_sol=v_sol, v_tokens=v_sol / price, r_tokens=700_000_000.0,
                 price_sol=price)


def record_with(trades: list[Trade], ev: TokenCreated | None = None) -> TokenRecord:
    rec = TokenRecord(created=ev or created(trades[0].mint if trades else "MintA111111111111111111111111111111111111pump"))
    for t in trades:
        rec.apply_trade(t)
    return rec
