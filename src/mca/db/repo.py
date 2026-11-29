"""Repository layer: all DB access goes through here so SQLite can be swapped for Postgres."""

from __future__ import annotations

import time
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import Table, delete, event, func, insert, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import Row
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from mca.db import schema as s
from mca.models import GateResult, TokenCreated, TokenState, Trade


def _rows(rows: Sequence[Row[Any]]) -> list[dict[str, Any]]:
    return [dict(r._mapping) for r in rows]


class Repo:
    """Async repository over SQLAlchemy Core."""

    def __init__(self, url: str) -> None:
        self.url = url
        self.engine: AsyncEngine = create_async_engine(url, future=True)
        if url.startswith("sqlite"):
            @event.listens_for(self.engine.sync_engine, "connect")
            def _pragmas(dbapi_conn: Any, _rec: Any) -> None:  # pragma: no cover - trivial
                cur = dbapi_conn.cursor()
                cur.execute("PRAGMA journal_mode=WAL")
                cur.execute("PRAGMA synchronous=NORMAL")
                cur.execute("PRAGMA busy_timeout=5000")
                cur.close()

    @classmethod
    def for_path(cls, db_path: str) -> Repo:
        """Create a repo for a SQLite file path (':memory:' supported)."""
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        return cls(f"sqlite+aiosqlite:///{db_path}")

    async def init(self) -> None:
        """Create tables (idempotent) and record schema version."""
        async with self.engine.begin() as conn:
            await conn.run_sync(s.metadata.create_all)
        await self.kv_set("schema_version", s.SCHEMA_VERSION)

    async def close(self) -> None:
        await self.engine.dispose()

    def _upsert(self, table: Table, values: dict[str, Any] | list[dict[str, Any]], keys: list[str],
                update_cols: list[str] | None = None) -> Any:
        ins = sqlite_insert(table) if self.url.startswith("sqlite") else pg_insert(table)
        stmt = ins.values(values)
        if update_cols is None:
            return stmt.on_conflict_do_nothing(index_elements=keys)
        return stmt.on_conflict_do_update(
            index_elements=keys, set_={c: getattr(stmt.excluded, c) for c in update_cols}
        )

    # ---- kv -------------------------------------------------------------
    async def kv_set(self, key: str, value: Any) -> None:
        async with self.engine.begin() as c:
            await c.execute(self._upsert(s.kv, {"key": key, "value": value}, ["key"], ["value"]))

    async def kv_get(self, key: str, default: Any = None) -> Any:
        async with self.engine.connect() as c:
            r = (await c.execute(select(s.kv.c.value).where(s.kv.c.key == key))).first()
        return r[0] if r else default

    # ---- tokens ---------------------------------------------------------
    async def upsert_token(self, t: TokenCreated) -> None:
        vals = {
            "mint": t.mint, "created_ts": t.ts, "name": t.name, "symbol": t.symbol, "uri": t.uri,
            "creator": t.creator, "bonding_curve": t.bonding_curve, "signature": t.signature,
            "slot": t.slot, "initial_buy_sol": t.initial_buy_sol, "initial_buy_tokens": t.initial_buy_tokens,
            "state": TokenState.NEW.value, "state_ts": t.ts, "source": t.source,
        }
        async with self.engine.begin() as c:
            await c.execute(self._upsert(s.tokens, vals, ["mint"]))

    async def set_token_state(self, mint: str, state: TokenState, ts: float, reason: str = "",
                              **extra: Any) -> None:
        async with self.engine.begin() as c:
            await c.execute(update(s.tokens).where(s.tokens.c.mint == mint).values(
                state=state.value, state_ts=ts, state_reason=reason, **extra))

    async def get_token(self, mint: str) -> dict[str, Any] | None:
        async with self.engine.connect() as c:
            r = (await c.execute(select(s.tokens).where(s.tokens.c.mint == mint))).first()
        return dict(r._mapping) if r else None

    async def tokens_by_creator(self, creator: str, before_ts: float) -> list[dict[str, Any]]:
        async with self.engine.connect() as c:
            rows = (await c.execute(select(s.tokens).where(
                s.tokens.c.creator == creator, s.tokens.c.created_ts < before_ts))).fetchall()
        return _rows(rows)

    async def count_name_dupes(self, name: str, symbol: str, since_ts: float, until_ts: float) -> int:
        async with self.engine.connect() as c:
            r = (await c.execute(select(func.count()).select_from(s.tokens).where(
                s.tokens.c.created_ts >= since_ts, s.tokens.c.created_ts < until_ts,
                (func.lower(s.tokens.c.name) == name.lower()) | (func.lower(s.tokens.c.symbol) == symbol.lower()),
            ))).scalar_one()
        return int(r)

    async def launches_between(self, since_ts: float, until_ts: float) -> int:
        async with self.engine.connect() as c:
            r = (await c.execute(select(func.count()).select_from(s.tokens).where(
                s.tokens.c.created_ts >= since_ts, s.tokens.c.created_ts < until_ts))).scalar_one()
        return int(r)

    async def migrations_between(self, since_ts: float, until_ts: float) -> int:
        async with self.engine.connect() as c:
            r = (await c.execute(select(func.count()).select_from(s.tokens).where(
                s.tokens.c.migrated_ts >= since_ts, s.tokens.c.migrated_ts < until_ts))).scalar_one()
        return int(r)

    async def all_tokens(self) -> list[dict[str, Any]]:
        async with self.engine.connect() as c:
            return _rows((await c.execute(select(s.tokens).order_by(s.tokens.c.created_ts))).fetchall())

    # ---- trades / snapshots ----------------------------------------------
    async def add_trades(self, trades: Iterable[Trade]) -> None:
        vals = [{
            "mint": t.mint, "ts": t.ts, "signature": t.signature, "slot": t.slot, "trader": t.trader,
            "is_buy": t.is_buy, "sol_amount": t.sol_amount, "token_amount": t.token_amount,
            "sol_estimated": t.sol_estimated, "price_sol": t.price_sol, "v_sol": t.v_sol,
            "v_tokens": t.v_tokens, "r_tokens": t.r_tokens, "fee_bps": t.fee_bps,
        } for t in trades]
        if not vals:
            return
        async with self.engine.begin() as c:
            await c.execute(self._upsert(s.trades, vals, ["signature", "mint", "trader", "is_buy", "token_amount"]))

    async def trades_for_mint(self, mint: str) -> list[dict[str, Any]]:
        async with self.engine.connect() as c:
            return _rows((await c.execute(select(s.trades).where(s.trades.c.mint == mint)
                                          .order_by(s.trades.c.ts, s.trades.c.id))).fetchall())

    async def add_snapshots(self, snaps: list[dict[str, Any]]) -> None:
        if not snaps:
            return
        cols = [c for c in snaps[0] if c not in ("mint", "offset_s")]
        async with self.engine.begin() as c:
            await c.execute(self._upsert(s.price_snapshots, snaps, ["mint", "offset_s"], cols))

    async def snapshots_for_mint(self, mint: str) -> list[dict[str, Any]]:
        async with self.engine.connect() as c:
            return _rows((await c.execute(select(s.price_snapshots).where(s.price_snapshots.c.mint == mint)
                                          .order_by(s.price_snapshots.c.offset_s))).fetchall())

    # ---- gates / features / decisions --------------------------------------
    async def add_gate_results(self, mint: str, ts: float, offset_s: int, results: list[GateResult]) -> None:
        if not results:
            return
        vals = [{"mint": mint, "ts": ts, "offset_s": offset_s, "gate": r.gate, "passed": r.passed,
                 "reason_code": r.reason_code, "details": r.details, "latency_ms": r.latency_ms,
                 "degraded": r.degraded} for r in results]
        async with self.engine.begin() as c:
            await c.execute(insert(s.gate_results), vals)

    async def gate_results_for(self, mint: str) -> list[dict[str, Any]]:
        async with self.engine.connect() as c:
            return _rows((await c.execute(select(s.gate_results).where(s.gate_results.c.mint == mint)
                                          .order_by(s.gate_results.c.id))).fetchall())

    async def all_gate_results(self) -> list[dict[str, Any]]:
        async with self.engine.connect() as c:
            return _rows((await c.execute(select(s.gate_results))).fetchall())

    async def recent_rejections(self, limit: int = 10) -> list[dict[str, Any]]:
        async with self.engine.connect() as c:
            rows = (await c.execute(select(s.gate_results, s.tokens.c.symbol)
                                    .join(s.tokens, s.tokens.c.mint == s.gate_results.c.mint, isouter=True)
                                    .where(s.gate_results.c.passed.is_(False))
                                    .order_by(s.gate_results.c.id.desc()).limit(limit))).fetchall()
        return _rows(rows)

    async def upsert_features(self, mint: str, offset_s: int, ts: float, features: dict[str, Any],
                              missing: list[str]) -> None:
        async with self.engine.begin() as c:
            await c.execute(self._upsert(s.feature_snapshots, {
                "mint": mint, "offset_s": offset_s, "ts": ts, "features": features, "missing": missing,
            }, ["mint", "offset_s"], ["ts", "features", "missing"]))

    async def all_features(self) -> list[dict[str, Any]]:
        async with self.engine.connect() as c:
            return _rows((await c.execute(select(s.feature_snapshots).order_by(s.feature_snapshots.c.ts))).fetchall())

    async def upsert_decision(self, row: dict[str, Any]) -> None:
        cols = [k for k in row if k not in ("mint", "offset_s")]
        async with self.engine.begin() as c:
            await c.execute(self._upsert(s.decisions, row, ["mint", "offset_s"], cols))

    async def all_decisions(self) -> list[dict[str, Any]]:
        async with self.engine.connect() as c:
            return _rows((await c.execute(select(s.decisions).order_by(s.decisions.c.ts))).fetchall())

    # ---- labels ----------------------------------------------------------
    async def upsert_labels(self, rows: list[dict[str, Any]]) -> None:
        if not rows:
            return
        cols = [k for k in rows[0] if k not in ("mint", "entry_kind", "horizon_min")]
        async with self.engine.begin() as c:
            await c.execute(self._upsert(s.labels, rows, ["mint", "entry_kind", "horizon_min"], cols))

    async def all_labels(self) -> list[dict[str, Any]]:
        async with self.engine.connect() as c:
            return _rows((await c.execute(select(s.labels))).fetchall())

    async def labels_for(self, mints: list[str]) -> list[dict[str, Any]]:
        if not mints:
            return []
        async with self.engine.connect() as c:
            return _rows((await c.execute(select(s.labels).where(s.labels.c.mint.in_(mints)))).fetchall())

    async def count_labeled_tokens(self) -> int:
        async with self.engine.connect() as c:
            r = (await c.execute(select(func.count(func.distinct(s.labels.c.mint))))).scalar_one()
        return int(r)

    # ---- alerts / feedback ---------------------------------------------------
    async def add_alert(self, row: dict[str, Any]) -> int | None:
        """Insert an alert; returns id, or None if this mint was already alerted (dedupe)."""
        async with self.engine.begin() as c:
            res = await c.execute(self._upsert(s.alerts, row, ["mint"]).returning(s.alerts.c.id))
            r = res.first()
        return int(r[0]) if r else None

    async def set_alert_message_id(self, alert_id: int, message_id: int | None, message: str) -> None:
        async with self.engine.begin() as c:
            await c.execute(update(s.alerts).where(s.alerts.c.id == alert_id).values(
                telegram_message_id=message_id, message=message))

    async def get_alert(self, alert_id: int) -> dict[str, Any] | None:
        async with self.engine.connect() as c:
            r = (await c.execute(select(s.alerts).where(s.alerts.c.id == alert_id))).first()
        return dict(r._mapping) if r else None

    async def alerts_between(self, since_ts: float, until_ts: float) -> list[dict[str, Any]]:
        async with self.engine.connect() as c:
            return _rows((await c.execute(select(s.alerts).where(
                s.alerts.c.ts >= since_ts, s.alerts.c.ts < until_ts).order_by(s.alerts.c.ts))).fetchall())

    async def add_feedback(self, ts: float, kind: str, mint: str | None, alert_id: int | None,
                           user_id: str | None) -> None:
        async with self.engine.begin() as c:
            await c.execute(insert(s.feedback).values(ts=ts, kind=kind, mint=mint, alert_id=alert_id,
                                                      user_id=user_id))

    async def all_feedback(self) -> list[dict[str, Any]]:
        async with self.engine.connect() as c:
            return _rows((await c.execute(select(s.feedback))).fetchall())

    # ---- paper -------------------------------------------------------------
    async def open_paper_trades(self) -> list[dict[str, Any]]:
        async with self.engine.connect() as c:
            return _rows((await c.execute(select(s.paper_trades).where(s.paper_trades.c.status == "OPEN")
                                          .order_by(s.paper_trades.c.id))).fetchall())

    async def tokens_in_states(self, states: Iterable[TokenState]) -> list[dict[str, Any]]:
        vals = [st.value for st in states]
        async with self.engine.connect() as c:
            return _rows((await c.execute(select(s.tokens).where(s.tokens.c.state.in_(vals))
                                          .order_by(s.tokens.c.created_ts))).fetchall())

    async def data_end_after(self, since_ts: float, gap_s: float, horizon_s: float) -> float | None:
        """Last trade ts before the first silence > gap_s in the *global* trade stream after since_ts
        (looking at most horizon_s ahead). pump.fun trades arrive several times a second, so a global
        silence means our process was down; None if no such gap in the horizon."""
        q = text("""
            SELECT prev FROM (
                SELECT ts, LAG(ts) OVER (ORDER BY ts) AS prev FROM trades WHERE ts >= :a AND ts <= :b
            ) WHERE prev IS NOT NULL AND ts - prev > :gap ORDER BY ts LIMIT 1""")
        async with self.engine.connect() as c:
            v = (await c.execute(q, {"a": since_ts, "b": since_ts + horizon_s, "gap": gap_s})).scalar()
        return float(v) if v is not None else None

    async def max_trade_ts(self) -> float | None:
        async with self.engine.connect() as c:
            v = (await c.execute(select(func.max(s.trades.c.ts)))).scalar()
        return float(v) if v is not None else None

    async def add_paper_trade(self, row: dict[str, Any]) -> int:
        async with self.engine.begin() as c:
            res = await c.execute(insert(s.paper_trades).values(**row).returning(s.paper_trades.c.id))
            return int(res.scalar_one())

    async def update_paper_trade(self, pid: int, **vals: Any) -> None:
        async with self.engine.begin() as c:
            await c.execute(update(s.paper_trades).where(s.paper_trades.c.id == pid).values(**vals))

    async def paper_trades(self, since_ts: float = 0, until_ts: float = float("inf")) -> list[dict[str, Any]]:
        async with self.engine.connect() as c:
            return _rows((await c.execute(select(s.paper_trades).where(
                s.paper_trades.c.signal_ts >= since_ts, s.paper_trades.c.signal_ts < until_ts)
                .order_by(s.paper_trades.c.signal_ts))).fetchall())

    # ---- model runs ------------------------------------------------------------
    async def add_model_run(self, row: dict[str, Any]) -> int:
        async with self.engine.begin() as c:
            res = await c.execute(insert(s.model_runs).values(**row).returning(s.model_runs.c.id))
            return int(res.scalar_one())

    async def mints_traded_by(self, wallets: Iterable[str]) -> set[str]:
        ws = list(wallets)
        if not ws:
            return set()
        async with self.engine.connect() as c:
            q = select(s.trades.c.mint).where(s.trades.c.trader.in_(ws)).distinct()
            return {r[0] for r in (await c.execute(q)).fetchall()}

    async def latest_model_run(self) -> dict[str, Any] | None:
        async with self.engine.connect() as c:
            r = (await c.execute(select(s.model_runs).order_by(s.model_runs.c.id.desc()).limit(1))).first()
        return dict(r._mapping) if r else None

    # ---- wallets / blocklist / smart wallets ------------------------------------------
    async def upsert_wallet(self, row: dict[str, Any]) -> None:
        cols = [k for k in row if k != "address"]
        async with self.engine.begin() as c:
            await c.execute(self._upsert(s.wallets, row, ["address"], cols))

    async def get_wallet(self, address: str) -> dict[str, Any] | None:
        async with self.engine.connect() as c:
            r = (await c.execute(select(s.wallets).where(s.wallets.c.address == address))).first()
        return dict(r._mapping) if r else None

    async def block(self, address: str, reason: str, ts: float | None = None) -> None:
        async with self.engine.begin() as c:
            await c.execute(self._upsert(s.blocklist, {"address": address, "reason": reason,
                                                       "ts": ts or time.time()}, ["address"], ["reason", "ts"]))

    async def is_blocked(self, address: str) -> str | None:
        async with self.engine.connect() as c:
            r = (await c.execute(select(s.blocklist.c.reason).where(s.blocklist.c.address == address))).first()
        return str(r[0]) if r else None

    async def add_smart_wallet(self, address: str, source: str, notes: str = "") -> None:
        async with self.engine.begin() as c:
            await c.execute(self._upsert(s.smart_wallets, {"address": address, "source": source,
                                                           "ts": time.time(), "notes": notes},
                                         ["address"], ["source", "ts", "notes"]))

    async def smart_wallets(self) -> set[str]:
        async with self.engine.connect() as c:
            return {r[0] for r in (await c.execute(select(s.smart_wallets.c.address))).fetchall()}

    # ---- stats / maintenance ---------------------------------------------------------
    async def table_counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        async with self.engine.connect() as c:
            for name, t in s.metadata.tables.items():
                out[name] = int((await c.execute(select(func.count()).select_from(t))).scalar_one())
        return out

    async def created_timestamps(self) -> list[float]:
        async with self.engine.connect() as c:
            return [float(r[0]) for r in (await c.execute(select(s.tokens.c.created_ts)
                                                          .order_by(s.tokens.c.created_ts))).fetchall()]

    async def compact(self, older_than_ts: float) -> int:
        """Delete raw trades of tokens that have NO labels and were created before `older_than_ts`.

        Labeled tokens (training rows) are never touched.
        """
        labeled = select(s.labels.c.mint).distinct()
        old_unlabeled = select(s.tokens.c.mint).where(s.tokens.c.created_ts < older_than_ts,
                                                      s.tokens.c.mint.not_in(labeled))
        async with self.engine.begin() as c:
            res = await c.execute(delete(s.trades).where(s.trades.c.mint.in_(old_unlabeled)))
        return int(res.rowcount or 0)
