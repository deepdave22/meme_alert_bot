"""Formatter snapshot, HTML escaping, Telegram 429/dry-run, command authorization, log redaction."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
from conftest import ROOT

from mca.alerts.commands import CommandProcessor
from mca.alerts.formatter import AlertView, format_alert, keyboard
from mca.alerts.telegram import TelegramClient
from mca.models import Confidence, Range, ScoreResult
from mca.util.logging import redact

SNAP = ROOT / "tests" / "snapshots"


def view(**kw: Any) -> AlertView:
    score = ScoreResult(opportunity_score=72, rug_risk=38, why=["41 unique buyers in 30s", "buy/sell 3.1"],
                        confidence=Confidence.LOW,
                        confidence_reason="rules mode; ML not validated (no model trained yet)",
                        upside=Range(p10=0.02, p50=0.25, p90=1.4), downside=Range(p10=-0.85, p50=-0.3, p90=-0.05),
                        p_tp_before_sl=0.31, expected_net_pct=-0.012, similar_count=212,
                        similar_median_return=0.18, similar_rug_rate=0.31)
    base: dict[str, Any] = dict(mint="So1Mint111111111111111111111111111111111pump", symbol="SYMBOL", age_s=45,
                                price_sol=0.000000032, mcap_sol=32.0, sol_usd=None, score=score, gates_passed=8,
                                gates_total=8, insider_pct=9, creator_pct=3, sniper_count=2)
    base.update(kw)
    return AlertView(**base)


def test_formatter_snapshot() -> None:
    text = format_alert(view())
    snap = SNAP / "alert_rules_mode.html"
    if not snap.exists():  # first run writes the snapshot (review it, then commit)
        snap.parent.mkdir(parents=True, exist_ok=True)
        snap.write_text(text, encoding="utf-8")
    assert text == snap.read_text(encoding="utf-8")


def test_formatter_escapes_html_and_shows_na_without_data() -> None:
    v = view(symbol="<b>X&Y</b>", degraded=["rugcheck"])
    v.score.upside = Range()
    v.score.downside = Range()
    v.score.p_tp_before_sl = None
    v.score.expected_net_pct = None
    t = format_alert(v)
    assert "&lt;b&gt;X&amp;Y&lt;/b&gt;" in t and "<b>X&Y</b>" not in t
    assert "not enough labeled similar launches" in t and "missing data: rugcheck" in t
    assert "UNVALIDATED (rules-based)" in t and "Confidence: <b>LOW</b>" in t


def test_keyboard_has_links_and_feedback() -> None:
    kb = keyboard("MINT", 7)
    assert [b["text"] for b in kb["inline_keyboard"][0]] == ["DexScreener", "Pump.fun", "RugCheck", "Solscan"]
    assert kb["inline_keyboard"][1][2]["callback_data"] == "fb:mute:7"


async def test_telegram_retries_on_429_respecting_retry_after() -> None:
    calls: list[int] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, json={"ok": False, "parameters": {"retry_after": 0.01}})
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 42}})

    tg = TelegramClient("123:abc", "999", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert await tg.send("hi") == 42 and len(calls) == 2
    await tg.aclose()


async def test_telegram_dry_run_writes_outbox(tmp_path: Path) -> None:
    out = tmp_path / "outbox.jsonl"
    tg = TelegramClient(None, None, str(out))
    assert tg.dry_run and await tg.send("<b>x</b>") == 1
    row = json.loads(out.read_text(encoding="utf-8"))
    assert row["parse_mode"] == "HTML" and row["text"] == "<b>x</b>"
    await tg.aclose()


async def test_commands_only_from_configured_chat(tmp_path: Path) -> None:
    class P:  # minimal pipeline stand-in
        class state:
            paused = False

    tg = TelegramClient(None, "999", str(tmp_path / "o.jsonl"))
    cp = CommandProcessor(P(), tg)  # type: ignore[arg-type]
    await cp.handle_update({"message": {"text": "/pause", "chat": {"id": 123}}})
    assert P.state.paused is False  # unauthorized chat ignored
    await cp.handle_update({"message": {"text": "/pause", "chat": {"id": 999}}})
    assert P.state.paused is True
    await tg.aclose()


def test_redaction() -> None:
    s = "POST https://api.telegram.org/bot123456:AAHabcdefghijklmnopqrstuvwxyz/sendMessage ?api-key=SECRET1"
    r = redact(s)
    assert "AAHabcdefghij" not in r and "SECRET1" not in r
