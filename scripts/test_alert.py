"""Send one clearly-labeled TEST alert (same as the /test_alert command). Dry-run writes to the outbox.

Usage: uv run python scripts/test_alert.py
"""

from __future__ import annotations

import asyncio

from _common import ROOT

from mca.alerts.commands import TEST_MINT, test_alert_text
from mca.alerts.formatter import keyboard
from mca.alerts.telegram import TelegramClient
from mca.config import Secrets, load_config


async def main() -> None:
    s = Secrets()
    cfg = load_config(ROOT / "config.yaml")
    tg = TelegramClient(s.telegram_bot_token.get_secret_value() if s.telegram_bot_token else None,
                        s.telegram_chat_id, str(ROOT / cfg.alerts.dry_run_outbox))
    mid = await tg.send(test_alert_text(), keyboard(TEST_MINT, None))
    await tg.aclose()
    if tg.dry_run:
        print(f"DRY-RUN (no TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID): written to {cfg.alerts.dry_run_outbox}")
    else:
        print("sent, message_id =", mid)


if __name__ == "__main__":
    asyncio.run(main())
