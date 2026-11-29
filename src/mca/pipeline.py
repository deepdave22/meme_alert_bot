"""The processing pipeline: one entry point (`handle`) for every event, live or replayed.

Everything is driven by event time (ts on events, Ticks for quiet periods), so a replay of recorded
events reproduces the same snapshots, decisions, alerts and paper trades.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from mca.alerts.formatter import AlertView, format_alert, format_followup, keyboard
from mca.config import AppConfig
from mca.db.repo import Repo
from mca.features.builder import build_features
from mca.ingest.base import DataSource
from mca.models import Event, GateResult, Migrated, ScoreResult, Tick, TokenCreated, TokenState, Trade
from mca.paper.simulator import simulate
from mca.safety.clusters import cluster_stats
from mca.safety.gates import GateContext, GatePipeline
from mca.safety.onchain import SolanaRpc
from mca.safety.rugcheck import RugcheckClient
from mca.scoring.labels import label_entry
from mca.scoring.scorer import Scorer
from mca.tracking.subscriptions import SubscriptionManager
from mca.tracking.token_tracker import TokenRecord, TokenTracker
from mca.util.logging import get_logger
from mca.util.metrics import METRICS
from mca.util.scheduler import Scheduler

log = get_logger("pipeline")


class Notifier(Protocol):
    async def send(self, text: str, reply_markup: dict[str, Any] | None = None,
                   reply_to: int | None = None) -> int | None: ...


class MemoryNotifier:
    """Collects messages in memory (replay/backtest/tests)."""

    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []

    async def send(self, text: str, reply_markup: dict[str, Any] | None = None,
                   reply_to: int | None = None) -> int | None:
        self.messages.append({"text": text, "reply_markup": reply_markup, "reply_to": reply_to})
        return len(self.messages)


@dataclass
class RuntimeState:
    paused: bool = False
    started_wall: float = field(default_factory=time.time)
    last_create_ts: float | None = None
    stream_down_warned: bool = False
    alert_times: deque[float] = field(default_factory=deque)
    create_times: deque[float] = field(default_factory=deque)
    migrate_times: deque[float] = field(default_factory=deque)
    last_flush: float = 0.0
    last_maint: float = 0.0
    last_compact: float = 0.0
    last_scorer_reload: float = 0.0
    sol_usd: float | None = None
    sol_usd_ts: float = 0.0


class Pipeline:
    def __init__(self, cfg: AppConfig, repo: Repo, notifier: Notifier, source: DataSource | None = None,
                 rpc: SolanaRpc | None = None, rugcheck: RugcheckClient | None = None,
                 http: httpx.AsyncClient | None = None, offline_gates_from: Repo | None = None,
                 live: bool = True, scorer: Scorer | None = None) -> None:
        self.cfg, self.repo, self.notifier, self.source = cfg, repo, notifier, source
        self.rpc, self.rugcheck, self.http = rpc, rugcheck, http
        self.offline_gates_from = offline_gates_from
        self.offline = not live
        self.live = live
        self.tracker = TokenTracker(cfg.tracking)
        self.subs = SubscriptionManager(cfg.tracking)
        self.sched = Scheduler()
        self.gates = GatePipeline(cfg)
        self.scorer = scorer or Scorer(cfg)
        self.state = RuntimeState()
        self.smart_wallets: set[str] = set()
        self.trade_buffer: list[Trade] = []
        self.now = 0.0
        self.recent_rejects: deque[dict[str, Any]] = deque(maxlen=50)

    # ------------------------------------------------------------------ setup
    async def start(self) -> None:
        self.smart_wallets = await self.repo.smart_wallets()
        await self.scorer.load(self.repo)

    async def recover_orphans(self) -> dict[str, int]:
        """Finish work a previous process left behind (crash, kill, container restart).

        Tracking lives in memory, so after a restart some tokens are still non-terminal in the DB and some
        paper trades are still OPEN. Per token, observed data ends at the first global silence in the trade
        stream after its launch (= the process that tracked it went down), capped by the last stored trade:
          * open tokens are labeled (``complete`` flags stay honest) and CLOSED with reason ``restart``;
          * paper trades whose whole window lies before that point are settled exactly as they would have been;
          * paper trades whose window overlaps the downtime are marked VOID/``restart_gap`` (their TP/SL
            path is unknown) and are excluded from PnL, never guessed.
        Must run before new events are processed.
        """
        last_alive = await self.repo.max_trade_ts()
        if last_alive is None:
            return {"tokens": 0, "paper_settled": 0, "paper_void": 0}
        open_states = (TokenState.NEW, TokenState.OBSERVING, TokenState.SCORED, TokenState.ALERTED,
                       TokenState.TRACKING_OUTCOME)
        by_mint = {pt["mint"]: pt for pt in await self.repo.open_paper_trades()}
        gap_s = self.cfg.tracking.restart_gap_s
        horizon = (self.cfg.tracking.max_track_minutes + self.cfg.paper.time_stop_min) * 60 + 3600

        async def data_end(since: float) -> float:
            g = await self.repo.data_end_after(since, gap_s, horizon)
            return min(g, last_alive) if g is not None else last_alive

        saved_now = self.now
        n_tok = settled = void = 0
        try:
            for row in await self.repo.tokens_in_states(open_states):
                self.now = await data_end(float(row["created_ts"]))
                rec = await self._rebuild_record(row)
                pt = by_mint.get(rec.mint)
                if pt is not None:
                    alert = await self.repo.get_alert(int(pt["alert_id"]))
                    rec.alert_id, rec.alert_ts = int(pt["alert_id"]), float(pt["signal_ts"])
                    rec.extra["paper_id"] = int(pt["id"])
                    rec.extra["alert_price"] = alert.get("entry_price") if alert else None
                self.tracker.records[rec.mint] = rec
                await self._close(rec, "restart")  # labels + settles the paper trade if its window is done
                n_tok += 1
                settled += int(bool(rec.extra.get("paper_done")))
            for pt in await self.repo.open_paper_trades():  # window overlaps downtime (or token already closed)
                end = await data_end(float(pt["signal_ts"]))
                trades = [self._trade_from_row(r) for r in await self.repo.trades_for_mint(pt["mint"])
                          if float(r["ts"]) <= end]
                res = simulate(self.cfg.paper, trades, float(pt["signal_ts"]), end)
                res.pop("signal_ts", None)
                if res["status"] == "OPEN":
                    await self.repo.update_paper_trade(int(pt["id"]), status="VOID", exit_reason="restart_gap")
                    void += 1
                else:
                    await self.repo.update_paper_trade(int(pt["id"]), **res)
                    settled += 1
        finally:
            self.now = saved_now
        out = {"tokens": n_tok, "paper_settled": settled, "paper_void": void, "last_alive_ts": int(last_alive)}
        if n_tok or settled or void:
            log.info("recovered_after_restart", **out)
        return out

    @staticmethod
    def _trade_from_row(r: dict[str, Any]) -> Trade:
        return Trade(**{k: r[k] for k in Trade.model_fields if k in r and r[k] is not None and k != "kind"})

    async def _rebuild_record(self, row: dict[str, Any]) -> TokenRecord:
        ev = TokenCreated(ts=float(row["created_ts"]), mint=row["mint"], name=row.get("name") or "",
                          symbol=row.get("symbol") or "", uri=row.get("uri") or "", creator=row.get("creator") or "",
                          bonding_curve=row.get("bonding_curve") or "", signature=row.get("signature") or "",
                          slot=row.get("slot"), initial_buy_sol=row.get("initial_buy_sol"),
                          initial_buy_tokens=row.get("initial_buy_tokens"), source=row.get("source") or "")
        rec = TokenRecord(created=ev)
        for r in await self.repo.trades_for_mint(rec.mint):
            if float(r["ts"]) <= self.now:  # only data observed by the process that tracked it
                rec.apply_trade(self._trade_from_row(r))
        rec.snap_idx = 10**9  # stored snapshots stay as they are; do not re-emit any
        rec.migrated_ts = row.get("migrated_ts")
        rec.state = TokenState(row["state"])
        return rec

    async def run(self, source: DataSource) -> None:
        self.source = source
        async for ev in source.events():
            await self.handle(ev)

    # ------------------------------------------------------------------ events
    async def handle(self, ev: Event) -> None:
        self.now = max(self.now, ev.ts)
        if isinstance(ev, Trade):
            if ev.quote_non_sol or ev.v_sol <= 0 or ev.price_sol <= 0:
                nrec = self.tracker.get(ev.mint)
                if nrec is not None:  # cannot price in SOL from the event prefix => stop tracking (logged)
                    METRICS.inc("tokens_non_sol_quote")
                    await self._close(nrec, "non_sol_quote_unsupported", label=False)
                await self.sched.run_due(self.now)
                return
            rec = self.tracker.on_trade(ev)
            if rec is not None:
                self.trade_buffer.append(ev)
                METRICS.inc("trades_processed")
        elif isinstance(ev, TokenCreated):
            await self._on_create(ev)
        elif isinstance(ev, Migrated):
            await self._on_migrated(ev)
        elif isinstance(ev, Tick):
            await self._on_tick(ev.ts)
        await self.sched.run_due(self.now)

    async def _on_create(self, ev: TokenCreated) -> None:
        rec = self.tracker.get(ev.mint)
        if rec is not None:  # second source (e.g. PumpPortal) enriches the same token
            c = rec.created
            if c.initial_buy_tokens is None and ev.initial_buy_tokens is not None:
                rec.created = c.model_copy(update={"initial_buy_tokens": ev.initial_buy_tokens,
                                                   "initial_buy_sol": ev.initial_buy_sol})
            return
        await self.repo.upsert_token(ev)  # log EVERY launch (no selection bias)
        self.state.last_create_ts = ev.ts
        METRICS.set("last_launch_ts", ev.ts)  # read by scripts/health.py (no second DB connection needed)
        self.state.create_times.append(ev.ts)
        self.state.stream_down_warned = False
        if not self.subs.add(ev.mint):
            METRICS.inc("tokens_over_capacity")
            await self.repo.set_token_state(ev.mint, TokenState.IGNORED, ev.ts, "capacity")
            if self.source:
                await self.source.untrack(ev.mint)
            return
        rec = self.tracker.add(ev)
        if self.source:
            await self.source.track(ev.mint)
        for off in self.cfg.decision.snapshots_s:
            self.sched.at(ev.ts + off, self._job_snapshot(ev.mint, off), f"snap{off}")
        METRICS.set("tracked_mints", len(self.subs.active))

    async def _on_migrated(self, ev: Migrated) -> None:
        self.state.migrate_times.append(ev.ts)
        rec = self.tracker.get(ev.mint)
        if rec and rec.migrated_ts is None:
            rec.migrated_ts = ev.ts
            await self.repo.set_token_state(ev.mint, rec.state, ev.ts, rec.state_reason, migrated_ts=ev.ts)

    async def _on_tick(self, now: float) -> None:
        self.tracker.advance_all(now)
        if now - self.state.last_flush >= 2:
            await self.flush()
            self.state.last_flush = now
        if now - self.state.last_maint >= 5:
            self.state.last_maint = now
            for rec in list(self.tracker.records.values()):
                reason = self.subs.close_reason(rec, now)
                if reason:
                    await self._close(rec, reason)
            await self._heartbeat(now)
            self._trim_regime(now)
        if self.state.last_scorer_reload == 0.0:
            self.state.last_scorer_reload = now
        elif now - self.state.last_scorer_reload >= self.cfg.model.knn_reload_minutes * 60:
            self.state.last_scorer_reload = now
            await self.flush()
            await self.scorer.load(self.repo)  # fresh kNN pool + labeled count (deterministic in event time)
            log.info("scorer_reloaded", labeled_tokens=self.scorer.total_labeled,
                     knn_pool=len(self.scorer.knn) if self.scorer.knn else 0)
        if self.live and now - self.state.last_compact >= 86400:
            self.state.last_compact = now
            days = self.cfg.storage.retention_days_unlabeled_trades
            n = await self.repo.compact(now - days * 86400)
            log.info("compaction", deleted_trades=n)

    async def flush(self) -> None:
        if self.trade_buffer:
            await self.repo.add_trades(self.trade_buffer)
            self.trade_buffer = []
        snaps = self.tracker.drain_snapshots()
        if snaps:
            await self.repo.add_snapshots(snaps)

    # ------------------------------------------------------------------ regime / heartbeat
    def _trim_regime(self, now: float) -> None:
        for dq in (self.state.create_times, self.state.migrate_times, self.state.alert_times):
            while dq and dq[0] < now - 3600:
                dq.popleft()

    def regime(self, ts: float) -> dict[str, float]:
        launches = sum(1 for t in self.state.create_times if ts - 3600 <= t <= ts)
        grads = sum(1 for t in self.state.migrate_times if ts - 3600 <= t <= ts)
        covered = ts - self.state.create_times[0] if self.state.create_times else 0.0
        if covered < 3000:  # <~1h of history: rate is not reliable yet
            return {}
        return {"launch_rate_1h": float(launches), "graduation_rate_1h": grads / max(launches, 1)}

    async def _heartbeat(self, now: float) -> None:
        if not self.live or self.state.last_create_ts is None:
            return
        quiet = now - self.state.last_create_ts
        if quiet >= self.cfg.alerts.heartbeat_minutes * 60 and not self.state.stream_down_warned:
            self.state.stream_down_warned = True
            METRICS.inc("stream_down_warnings")
            await self.notifier.send(f"🚨 Stream down? No launches ingested for {quiet / 60:.0f} min.")

    # ------------------------------------------------------------------ jobs
    def _job_snapshot(self, mint: str, offset: int) -> Any:
        async def job() -> None:
            rec = self.tracker.get(mint)
            if rec is None or rec.state == TokenState.CLOSED:
                return
            self.tracker.advance_one(rec, rec.created_ts + offset + 1e-9)
            if offset in self.cfg.decision.decision_snapshots_s and rec.state in (
                    TokenState.NEW, TokenState.OBSERVING, TokenState.SCORED):
                await self._decide(rec, offset)
            feats, missing = build_features(rec, offset, self.cfg, self.smart_wallets,
                                            self.regime(rec.created_ts + offset))
            await self.repo.upsert_features(mint, offset, rec.created_ts + offset, feats, missing)
            rec.extra[f"features_{offset}"] = feats
        return job

    async def _run_gates(self, rec: TokenRecord, offset: int) -> list[GateResult]:
        ts = rec.created_ts + offset
        stored: dict[str, dict[str, Any]] = {}
        if self.offline and self.offline_gates_from is not None:
            for r in await self.offline_gates_from.gate_results_for(rec.mint):
                stored[r["gate"]] = r
        ctx = GateContext(rec=rec, now=ts, cfg=self.cfg, repo=self.repo, rpc=self.rpc, rugcheck=self.rugcheck,
                          http=self.http, offline=self.offline, stored=stored)
        results = await self.gates.run(ctx)
        rec.gates_done, rec.gate_results = True, results
        rec.extra["gates_ts"] = ts
        await self.repo.add_gate_results(rec.mint, ts, offset, results)
        return results

    async def _decide(self, rec: TokenRecord, offset: int) -> None:
        ts = rec.created_ts + offset
        if rec.state == TokenState.NEW:  # no trades yet: still observed and scored (no selection bias)
            rec.transition(TokenState.OBSERVING, "no_trades_yet")
        if not rec.gates_done:
            results = await self._run_gates(rec, offset)
            failed = [r for r in results if not r.passed]
            if failed:
                rec.transition(TokenState.REJECTED, failed[0].reason_code)
                self.recent_rejects.appendleft({"mint": rec.mint, "symbol": rec.created.symbol, "ts": ts,
                                                "gate": failed[0].gate, "reason": failed[0].reason_code})
                await self.repo.set_token_state(rec.mint, TokenState.REJECTED, ts, failed[0].reason_code,
                                                decision_ts=ts)
                await self._record_decision(rec, offset, None, False, "rejected")
                rec.transition(TokenState.TRACKING_OUTCOME, "rejected")
                return
        feats, _missing = build_features(rec, offset, self.cfg, self.smart_wallets, self.regime(ts))
        score = await self.scorer.score(feats, self.repo, ts)
        rec.extra["last_score"] = {"offset": offset, "opp": score.opportunity_score, "rug": score.rug_risk}
        if rec.state != TokenState.SCORED:
            rec.transition(TokenState.SCORED)
        suppressed = ""
        if score.should_alert:
            suppressed = self._alert_block_reason(ts)
        alerted = False
        if score.should_alert and not suppressed:
            alerted = await self._alert(rec, offset, score, feats)
            if not alerted:
                suppressed = "dedupe"
        await self._record_decision(rec, offset, score, alerted, suppressed)
        if alerted:
            return
        if offset == max(self.cfg.decision.decision_snapshots_s):
            rec.transition(TokenState.IGNORED, suppressed or "below_threshold")
            await self.repo.set_token_state(rec.mint, TokenState.IGNORED, ts, suppressed or "below_threshold",
                                            decision_ts=ts)
            rec.transition(TokenState.TRACKING_OUTCOME, "ignored")

    def _alert_block_reason(self, ts: float) -> str:
        if self.state.paused:
            return "paused"
        recent = [t for t in self.state.alert_times if ts - 3600 < t <= ts]
        if len(recent) >= self.cfg.alerts.max_per_hour:
            METRICS.inc("alerts_rate_limited")
            return "rate_limited"
        return ""

    async def _record_decision(self, rec: TokenRecord, offset: int, score: ScoreResult | None, alerted: bool,
                               suppressed: str) -> None:
        await self.repo.upsert_decision({
            "mint": rec.mint, "offset_s": offset, "ts": rec.created_ts + offset,
            "mode": score.mode if score else None,
            "opportunity": score.opportunity_score if score else None,
            "rug_risk": score.rug_risk if score else None,
            "gates_passed": all(r.passed for r in rec.gate_results),
            "should_alert": bool(score and score.should_alert), "alerted": alerted,
            "suppressed_reason": suppressed or None,
            "payload": score.model_dump(mode="json") if score else None,
        })

    async def _alert(self, rec: TokenRecord, offset: int, score: ScoreResult, feats: dict[str, Any]) -> bool:
        ts = rec.created_ts + offset
        price = feats.get("price_sol")
        alert_id = await self.repo.add_alert({
            "mint": rec.mint, "ts": ts, "offset_s": offset, "mode": score.mode,
            "opportunity": score.opportunity_score, "rug_risk": score.rug_risk,
            "confidence": score.confidence.value, "entry_price": price, "payload": score.model_dump(mode="json"),
        })
        if alert_id is None:
            return False
        cs = cluster_stats(rec, self.cfg.gates.clusters.early_slots, ts)
        p = self.cfg.paper
        view = AlertView(
            mint=rec.mint, symbol=rec.created.symbol, age_s=offset, price_sol=price, mcap_sol=feats.get("mcap_sol"),
            sol_usd=self.state.sol_usd, score=score, gates_passed=sum(r.passed for r in rec.gate_results),
            gates_total=len(rec.gate_results), degraded=[r.gate for r in rec.gate_results if r.degraded],
            insider_pct=cs.insider_supply_pct, creator_pct=cs.creator_pct, sniper_count=cs.sniper_count,
            tp=p.take_profit, sl=p.stop_loss, time_stop_min=p.time_stop_min)
        text = format_alert(view)
        msg_id = await self.notifier.send(text, keyboard(rec.mint, alert_id))
        await self.repo.set_alert_message_id(alert_id, msg_id, text)
        rec.alert_id, rec.alert_ts = alert_id, ts
        rec.extra["alert_msg_id"], rec.extra["alert_price"] = msg_id, price
        self.state.alert_times.append(ts)
        METRICS.inc("alerts_sent")
        rec.transition(TokenState.ALERTED)
        await self.repo.set_token_state(rec.mint, TokenState.ALERTED, ts, "alert", decision_ts=ts)
        rec.transition(TokenState.TRACKING_OUTCOME, "alerted")
        if p.enabled:
            pid = await self.repo.add_paper_trade({"alert_id": alert_id, "mint": rec.mint, "signal_ts": ts,
                                                   "status": "OPEN"})
            rec.extra["paper_id"] = pid
            done_ts = ts + p.entry_delay_s + p.time_stop_min * 60 + 1
            self.sched.at(done_ts, self._job_paper(rec.mint), "paper")
        for m in self.cfg.alerts.followup_minutes:
            self.sched.at(ts + m * 60, self._job_followup(rec.mint, m), f"followup{m}")
        return True

    def _job_paper(self, mint: str) -> Any:
        async def job() -> None:
            rec = self.tracker.get(mint)
            if rec is not None:
                await self._settle_paper(rec, self.now)
        return job

    async def _settle_paper(self, rec: TokenRecord, data_end: float) -> None:
        pid = rec.extra.get("paper_id")
        if pid is None or rec.alert_ts is None or rec.extra.get("paper_done"):
            return
        row = simulate(self.cfg.paper, rec.trades, rec.alert_ts, data_end)
        if row["status"] == "OPEN":
            return
        row.pop("signal_ts", None)
        await self.repo.update_paper_trade(pid, **row)
        rec.extra["paper_done"] = True
        METRICS.inc("paper_closed")

    def _job_followup(self, mint: str, minutes: int) -> Any:
        async def job() -> None:
            rec = self.tracker.get(mint)
            if rec is None or rec.alert_ts is None:
                return
            lab = label_entry(rec.trades, rec.alert_ts, minutes, self.cfg.labels, self._insiders(rec), self.now,
                              entry_price=rec.extra.get("alert_price"))
            if lab is None:
                return
            await self.notifier.send(
                format_followup(rec.created.symbol, minutes, lab["final_return"], lab["max_return"],
                                lab["max_drawdown"], lab["rugged"]), reply_to=rec.extra.get("alert_msg_id"))
        return job

    def _insiders(self, rec: TokenRecord) -> set[str]:
        cs = cluster_stats(rec, self.cfg.gates.clusters.early_slots, rec.created_ts + 120)
        return {rec.creator, *cs.sniper_wallets}

    # ------------------------------------------------------------------ closing / labels
    async def _close(self, rec: TokenRecord, reason: str, label: bool = True) -> None:
        now = self.now
        self.tracker.advance_one(rec, now)
        await self._settle_paper(rec, now)
        rows: list[dict[str, Any]] = []
        insiders = self._insiders(rec)
        entries: list[tuple[str, float, float | None]] = [
            (f"snap{o}", rec.created_ts + o, None) for o in self.cfg.decision.decision_snapshots_s] if label else []
        if rec.alert_ts is not None and label:
            entries.append(("alert", rec.alert_ts, rec.extra.get("alert_price")))
        # A token closed as "dead" (no curve trades for N min) has a final price path, so its labels are
        # complete. Migrated tokens keep trading on an AMM we don't observe => data ends at migration.
        data_end = now
        if rec.migrated_ts is not None:
            data_end = rec.migrated_ts
        elif reason == "dead":
            data_end = float("inf")
        for kind, ets, eprice in entries:
            if ets > now:
                continue
            for h in self.cfg.labels.horizons_min:
                lab = label_entry(rec.trades, ets, h, self.cfg.labels, insiders, data_end, entry_price=eprice)
                if lab is not None:
                    rows.append({"mint": rec.mint, "entry_kind": kind, **lab})
        await self.repo.upsert_labels(rows)
        await self.flush()
        if rec.state not in (TokenState.TRACKING_OUTCOME, TokenState.CLOSED):
            # closed before a final decision (e.g. died early): still a labeled, logged token
            rec.state = TokenState.TRACKING_OUTCOME
        rec.transition(TokenState.CLOSED, reason)
        await self.repo.set_token_state(rec.mint, TokenState.CLOSED, now, reason, closed_ts=now)
        await self._update_creator(rec)
        self.subs.remove(rec.mint)
        if self.source:
            await self.source.untrack(rec.mint)
        self.tracker.remove(rec.mint)
        METRICS.inc("tokens_closed")
        METRICS.set("tracked_mints", len(self.subs.active))

    async def _update_creator(self, rec: TokenRecord) -> None:
        if not rec.creator:
            return
        prev = await self.repo.get_wallet(rec.creator) or {}
        rugged = any(r for r in [self._was_rugged(rec)] if r)
        launches = int(prev.get("launches") or 0) + 1
        life = (self.now - rec.created_ts) / 60
        avg = ((prev.get("avg_lifespan_min") or 0) * (launches - 1) + life) / launches
        await self.repo.upsert_wallet({"address": rec.creator, "kind": "creator", "launches": launches,
                                       "rugs": int(prev.get("rugs") or 0) + int(rugged),
                                       "avg_lifespan_min": avg, "updated_ts": self.now})

    def _was_rugged(self, rec: TokenRecord) -> bool:
        lab = label_entry(rec.trades, rec.created_ts + min(self.cfg.decision.decision_snapshots_s),
                          max(self.cfg.labels.horizons_min), self.cfg.labels, self._insiders(rec), self.now)
        return bool(lab and lab["rugged"])

    async def shutdown(self) -> None:
        """Close all tracked tokens (labels with complete=False where windows are unfinished) and flush."""
        await self.sched.run_due(self.now)
        for rec in list(self.tracker.records.values()):
            await self._close(rec, "shutdown")
        await self.flush()
