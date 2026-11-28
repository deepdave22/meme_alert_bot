"""Telegram Bot API over plain httpx (no extra dependency).

- HTML parse mode; callers must escape (formatter.esc).
- 429 handling respects `parameters.retry_after`.
- Dry-run when TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID are unset: messages are appended to an outbox JSONL
  and logged instead of being sent.
- The bot token never appears in logs (URLs are redacted by util.logging.redact).
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import httpx

from mca.util.logging import get_logger, redact
from mca.util.metrics import METRICS

log = get_logger("telegram")


class TelegramClient:
    def __init__(self, token: str | None, chat_id: str | None, outbox: str = "data/outbox.jsonl",
                 client: httpx.AsyncClient | None = None, max_retries: int = 3) -> None:
        self.token, self.chat_id = token, chat_id
        self.dry_run = not (token and chat_id)
        self.outbox = Path(outbox)
        self.client = client or httpx.AsyncClient(timeout=35)
        self.max_retries = max_retries
        self._fake_id = 0

    def _url(self, method: str) -> str:
        return f"https://api.telegram.org/bot{self.token}/{method}"

    async def call(self, method: str, payload: dict[str, Any], timeout: float = 15) -> dict[str, Any] | None:
        """Call a Bot API method; returns `result` or None on failure."""
        if self.dry_run:
            return None
        for attempt in range(self.max_retries + 1):
            try:
                r = await self.client.post(self._url(method), json=payload, timeout=timeout)
                body = r.json()
            except (httpx.HTTPError, json.JSONDecodeError) as e:
                METRICS.inc("telegram_errors")
                log.warning("telegram_error", method=method, error=redact(f"{type(e).__name__}"))
                await asyncio.sleep(min(2 ** attempt, 10))
                continue
            if r.status_code == 429:
                ra = float((body.get("parameters") or {}).get("retry_after", 1))
                METRICS.inc("telegram_429")
                log.warning("telegram_rate_limited", retry_after=ra)
                await asyncio.sleep(ra)
                continue
            if not body.get("ok"):
                METRICS.inc("telegram_errors")
                log.warning("telegram_not_ok", method=method, description=str(body.get("description"))[:200])
                return None
            res: dict[str, Any] = body.get("result")
            return res
        return None

    async def send(self, text: str, reply_markup: dict[str, Any] | None = None,
                   reply_to: int | None = None) -> int | None:
        """Send an HTML message. Returns message_id (fake incrementing id in dry-run)."""
        payload: dict[str, Any] = {"chat_id": self.chat_id, "text": text, "parse_mode": "HTML",
                                   "disable_web_page_preview": True}
        if reply_markup:
            payload["reply_markup"] = reply_markup
        if reply_to:
            payload["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
        METRICS.inc("telegram_sent")
        if self.dry_run:
            self._fake_id += 1
            self.outbox.parent.mkdir(parents=True, exist_ok=True)
            with self.outbox.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"ts": time.time(), "fake_message_id": self._fake_id, **payload},
                                   ensure_ascii=False) + "\n")
            log.info("telegram_dry_run", chars=len(text), reply_to=reply_to)
            return self._fake_id
        res = await self.call("sendMessage", payload)
        return int(res["message_id"]) if res else None

    async def get_updates(self, offset: int | None, timeout: int = 25) -> list[dict[str, Any]]:
        if self.dry_run:
            await asyncio.sleep(timeout)
            return []
        payload: dict[str, Any] = {"timeout": timeout, "allowed_updates": ["message", "callback_query"]}
        if offset is not None:
            payload["offset"] = offset
        res = await self.call("getUpdates", payload, timeout=timeout + 10)
        return list(res) if isinstance(res, list) else []

    async def answer_callback(self, callback_id: str, text: str) -> None:
        await self.call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text})

    async def aclose(self) -> None:
        await self.client.aclose()
