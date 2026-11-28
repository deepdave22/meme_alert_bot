"""Telegram commands + inline-button feedback. Only TELEGRAM_CHAT_ID may issue commands.

/status /stats /pause /resume /threshold <path> <value> /top /lastrejects /test_alert /help
"""

from __future__ import annotations

import html
import time
from typing import TYPE_CHECKING, Any

from mca.alerts.formatter import AlertView, format_alert, keyboard
from mca.config import set_by_path
from mca.models import Confidence, ScoreResult
from mca.util.logging import get_logger
from mca.util.metrics import METRICS

if TYPE_CHECKING:
    from mca.alerts.telegram import TelegramClient
    from mca.pipeline import Pipeline

log = get_logger("commands")

TEST_MINT = "TEST1111111111111111111111111111111111111pump"


def test_alert_text() -> str:
    """A clearly-labeled TEST alert using the real formatter."""
    score = ScoreResult(opportunity_score=72, rug_risk=38, why=["TEST MESSAGE — not a real signal"],
                        confidence=Confidence.LOW, confidence_reason="test alert")
    v = AlertView(mint=TEST_MINT, symbol="TEST", age_s=45, price_sol=0.000000032, mcap_sol=32.0, sol_usd=None,
                  score=score, gates_passed=8, gates_total=8, insider_pct=9, creator_pct=3, sniper_count=2)
    return "🧪 <b>TEST ALERT</b>\n" + format_alert(v)


class CommandProcessor:
    def __init__(self, pipeline: Pipeline, tg: TelegramClient) -> None:
        self.p, self.tg = pipeline, tg
        self.offset: int | None = None

    def authorized(self, chat_id: Any) -> bool:
        return self.tg.chat_id is not None and str(chat_id) == str(self.tg.chat_id)

    async def poll_forever(self) -> None:
        while True:
            try:
                updates = await self.tg.get_updates(self.offset)
            except Exception as e:  # noqa: BLE001
                log.warning("getupdates_failed", error=type(e).__name__)
                continue
            for u in updates:
                self.offset = int(u["update_id"]) + 1
                try:
                    await self.handle_update(u)
                except Exception as e:  # noqa: BLE001
                    log.warning("update_failed", error=type(e).__name__)

    async def handle_update(self, u: dict[str, Any]) -> None:
        if "callback_query" in u:
            await self._callback(u["callback_query"])
            return
        msg = u.get("message") or {}
        text = (msg.get("text") or "").strip()
        if not text.startswith("/"):
            return
        if not self.authorized((msg.get("chat") or {}).get("id")):
            METRICS.inc("unauthorized_commands")
            return
        cmd, *args = text.split()
        cmd = cmd.split("@")[0].lower()
        reply = await self.dispatch(cmd, args)
        if reply:
            await self.tg.send(reply)

    async def dispatch(self, cmd: str, args: list[str]) -> str | None:
        p = self.p
        if cmd == "/test_alert":
            await self.tg.send(test_alert_text(), keyboard(TEST_MINT, None))
            return None
        if cmd == "/pause":
            p.state.paused = True
            return "⏸ Alerts paused (ingestion and logging continue)."
        if cmd == "/resume":
            p.state.paused = False
            return "▶️ Alerts resumed."
        if cmd == "/status":
            return self.status()
        if cmd == "/stats":
            return await self.stats()
        if cmd == "/threshold":
            if len(args) != 2:
                return "Usage: /threshold rules_v0.alert_min_opportunity 65"
            try:
                v = set_by_path(p.cfg, args[0], args[1])
            except (AttributeError, KeyError, ValueError) as e:
                return f"❌ {html.escape(type(e).__name__)}: {html.escape(args[0])}"
            return f"✅ {html.escape(args[0])} = {html.escape(str(v))} (runtime only; edit config.yaml to persist)"
        if cmd == "/top":
            return self.top()
        if cmd == "/lastrejects":
            return self.last_rejects()
        if cmd in ("/help", "/start"):
            return ("/status /stats /pause /resume /threshold &lt;path&gt; &lt;value&gt; /top /lastrejects "
                    "/test_alert")
        return None

    def status(self) -> str:
        m = METRICS.snapshot()
        p = self.p
        up = time.time() - p.state.started_wall
        lph = len(p.state.create_times) if p.regime(p.now) else None
        return (f"🟢 <b>Status</b>\nuptime {up / 3600:.1f}h · paused={p.state.paused}\n"
                f"stream: solana_logs={int(m.get('ws_connected_solana_logs', 0))} "
                f"pumpportal={int(m.get('ws_connected_pumpportal', 0))} "
                f"reconnects={int(m.get('ws_reconnects_solana_logs', 0) + m.get('ws_reconnects_pumpportal', 0))}\n"
                f"launches ingested {int(m.get('launches_ingested', 0))} · last hour {lph if lph is not None else 'n/a'}\n"
                f"tracked {len(p.subs.active)} · queue {int(m.get('queue_depth', 0))} · "
                f"dropped {int(m.get('events_dropped', 0))}\n"
                f"alerts {int(m.get('alerts_sent', 0))} · gate p95 {m.get('gate_pipeline_ms_p95') or 0:.0f} ms")

    async def stats(self) -> str:
        from mca.reports.daily import build_report, format_report

        now = self.p.now or time.time()
        rep = await build_report(self.p.repo, self.p.cfg, now - 86400, now, self.p.scorer)
        return format_report(rep, title="Stats (last 24h)")

    def top(self) -> str:
        cands = []
        for rec in self.p.tracker.records.values():
            s = rec.extra.get("last_score")
            if s and rec.alert_id is None:
                cands.append((s["opp"], s["rug"], rec.created.symbol, rec.mint))
        cands.sort(reverse=True)
        if not cands:
            return "No scored open candidates."
        lines = [f"{html.escape(sym)} opp {o:.0f} · rug {r:.0f} · <code>{m}</code>" for o, r, sym, m in cands[:8]]
        return "🏁 <b>Top open candidates</b>\n" + "\n".join(lines)

    def last_rejects(self) -> str:
        rows = list(self.p.recent_rejects)[:10]
        if not rows:
            return "No rejections yet."
        lines = [f"{html.escape(r['symbol'] or '?')} · {r['gate']}: {r['reason']}" for r in rows]
        return "🚫 <b>Recent rejections</b>\n" + "\n".join(lines)

    async def _callback(self, cq: dict[str, Any]) -> None:
        chat_id = ((cq.get("message") or {}).get("chat") or {}).get("id")
        if not self.authorized(chat_id):
            return
        data = str(cq.get("data") or "")
        parts = data.split(":")
        if len(parts) != 3 or parts[0] != "fb":
            return
        kind, alert_id = parts[1], int(parts[2])
        alert = await self.p.repo.get_alert(alert_id)
        mint = alert["mint"] if alert else None
        await self.p.repo.add_feedback(time.time(), kind, mint, alert_id, str((cq.get("from") or {}).get("id")))
        text = "Thanks — feedback saved."
        if kind == "mute" and mint:
            tok = await self.p.repo.get_token(mint)
            if tok and tok.get("creator"):
                await self.p.repo.block(tok["creator"], f"muted via alert {alert_id}")
                text = "Creator muted (added to blocklist)."
        await self.tg.answer_callback(str(cq.get("id")), text)
