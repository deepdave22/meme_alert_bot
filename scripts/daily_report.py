"""Build the daily report for the last N hours, save it to data/reports/, optionally send to Telegram.

Usage: uv run python scripts/daily_report.py [--hours 24] [--send]
"""

from __future__ import annotations

import argparse
import asyncio
import time

from _common import ROOT, open_repo

from mca.alerts.telegram import TelegramClient
from mca.config import Secrets
from mca.reports.daily import build_report, format_report, save_report
from mca.scoring.scorer import Scorer


async def main(hours: float, send: bool) -> None:
    cfg, repo = await open_repo()
    sc = Scorer(cfg)
    await sc.load(repo)
    end = time.time()
    rep = await build_report(repo, cfg, end - hours * 3600, end, sc)
    path = save_report(rep, str(ROOT / "data/reports"))
    text = format_report(rep, f"Report (last {hours:.0f}h)")
    print(text.replace("<b>", "").replace("</b>", "").replace("<i>", "").replace("</i>", ""))
    print("saved:", path)
    if send:
        s = Secrets()
        tg = TelegramClient(s.telegram_bot_token.get_secret_value() if s.telegram_bot_token else None,
                            s.telegram_chat_id, str(ROOT / cfg.alerts.dry_run_outbox))
        await tg.send(text)
        await tg.aclose()
    await repo.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=float, default=24)
    ap.add_argument("--send", action="store_true")
    a = ap.parse_args()
    asyncio.run(main(a.hours, a.send))
