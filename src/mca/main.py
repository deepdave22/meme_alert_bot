"""Entry point: `python -m mca.main` (live) — ingestion, pipeline, Telegram commands, metrics, daily report."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import signal
import time
from collections.abc import AsyncIterator

import httpx

from mca.alerts.commands import CommandProcessor
from mca.alerts.telegram import TelegramClient
from mca.config import Secrets, load_config
from mca.db.repo import Repo
from mca.ingest.base import DataSource
from mca.ingest.merged import MergedSource
from mca.ingest.pumpportal import PumpPortalSource
from mca.ingest.replay import EventRecorder
from mca.ingest.solana_logs import SolanaLogsSource
from mca.models import Event
from mca.pipeline import Pipeline
from mca.reports.daily import build_report, format_report, save_report
from mca.safety.onchain import SolanaRpc
from mca.safety.rugcheck import RugcheckClient
from mca.util.logging import get_logger, setup_logging
from mca.util.metrics import METRICS, serve_metrics

log = get_logger("main")


class RecordingSource(DataSource):
    """Wraps a source and records every non-tick event for replay/training."""

    name = "recording"

    def __init__(self, inner: DataSource, recorder: EventRecorder | None) -> None:
        self.inner, self.recorder = inner, recorder

    async def events(self) -> AsyncIterator[Event]:
        n = 0
        async for ev in self.inner.events():
            if self.recorder:
                self.recorder.write(ev)
                n += 1
                if n % 500 == 0:
                    self.recorder.flush()
            yield ev

    async def track(self, mint: str) -> None:
        await self.inner.track(mint)

    async def untrack(self, mint: str) -> None:
        await self.inner.untrack(mint)

    async def close(self) -> None:
        await self.inner.close()
        if self.recorder:
            self.recorder.close()


async def sol_usd_loop(p: Pipeline, client: httpx.AsyncClient) -> None:
    """Optional SOL/USD for display only (CoinGecko free endpoint, no key). Failures are ignored."""
    while True:
        try:
            r = await client.get("https://api.coingecko.com/api/v3/simple/price",
                                 params={"ids": "solana", "vs_currencies": "usd"}, timeout=10)
            p.state.sol_usd = float(r.json()["solana"]["usd"])
        except Exception:  # noqa: BLE001
            if p.cfg.alerts.sol_usd_fallback:
                p.state.sol_usd = p.cfg.alerts.sol_usd_fallback
        await asyncio.sleep(600)


async def metrics_log_loop(interval: float) -> None:
    while True:
        await asyncio.sleep(interval)
        log.info("metrics", **{k: v for k, v in METRICS.snapshot().items() if v is not None})


async def daily_report_loop(p: Pipeline, tg: TelegramClient) -> None:
    while True:
        now = time.time()
        await asyncio.sleep(86400 - (now % 86400) + 5)  # just after 00:00 UTC
        end = time.time()
        rep = await build_report(p.repo, p.cfg, end - 86400, end, p.scorer)
        save_report(rep)
        await tg.send(format_report(rep))


async def amain(duration_s: float | None, force_disconnect_after: float | None) -> None:
    secrets = Secrets()
    cfg = load_config(secrets.mca_config)
    setup_logging()
    repo = Repo.for_path(cfg.storage.db_path)
    await repo.init()
    tg = TelegramClient(secrets.telegram_bot_token.get_secret_value() if secrets.telegram_bot_token else None,
                        secrets.telegram_chat_id, cfg.alerts.dry_run_outbox)
    if tg.dry_run:
        log.warning("telegram_dry_run", outbox=cfg.alerts.dry_run_outbox,
                    hint="set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env to send real messages")
    ws_url = secrets.solana_rpc_ws_url.get_secret_value() if secrets.solana_rpc_ws_url else cfg.ingest.solana_ws_url
    http_url = (secrets.solana_rpc_http_url.get_secret_value() if secrets.solana_rpc_http_url else cfg.rpc.http_url)
    i = cfg.ingest
    sources: list[DataSource] = []
    logs_src = None
    if i.solana_logs_enabled:
        logs_src = SolanaLogsSource(ws_url, i.commitment, i.reconnect_base_s, i.reconnect_max_s, i.idle_timeout_s)
        sources.append(logs_src)
    pp_src = None
    if i.pumpportal_enabled:
        pp_src = PumpPortalSource(i.pumpportal_url, i.reconnect_base_s, i.reconnect_max_s, max(i.idle_timeout_s, 120))
        sources.append(pp_src)
    merged = MergedSource(sources, i.queue_maxsize, i.dedupe_cache_size, i.tick_interval_s)
    recorder = EventRecorder(cfg.storage.raw_dir) if cfg.storage.record_raw_events else None
    source = RecordingSource(merged, recorder)
    http = httpx.AsyncClient(timeout=10, follow_redirects=True)
    rpc = SolanaRpc(cfg.rpc, http_url)
    rugcheck = RugcheckClient(cfg.rugcheck) if cfg.rugcheck.enabled else None
    p = Pipeline(cfg, repo, tg, source=source, rpc=rpc, rugcheck=rugcheck, http=http, live=True)
    await p.start()
    await p.recover_orphans()  # finish tokens/paper trades a previous run left open
    cmds = CommandProcessor(p, tg)
    server = await serve_metrics(cfg.metrics.http_port)
    tasks = [asyncio.create_task(cmds.poll_forever(), name="telegram_commands"),
             asyncio.create_task(metrics_log_loop(cfg.metrics.summary_interval_s), name="metrics_log"),
             asyncio.create_task(daily_report_loop(p, tg), name="daily_report")]
    if cfg.alerts.sol_usd_fetch:
        tasks.append(asyncio.create_task(sol_usd_loop(p, http), name="sol_usd"))
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError, RuntimeError):
            loop.add_signal_handler(sig, stop.set)
    if duration_s:
        loop.call_later(duration_s, stop.set)
    if force_disconnect_after and logs_src is not None:
        async def _force() -> None:
            await asyncio.sleep(force_disconnect_after)
            log.warning("forcing_disconnect_for_test")
            await logs_src.ws.force_disconnect()
            if pp_src is not None:
                await pp_src.ws.force_disconnect()
        tasks.append(asyncio.create_task(_force()))

    async def consume() -> None:
        ev: Event
        async for ev in source.events():
            await p.handle(ev)

    consumer = asyncio.create_task(consume(), name="pipeline")
    log.info("started", db=cfg.storage.db_path, dry_run=tg.dry_run, metrics_port=cfg.metrics.http_port)
    try:
        done, _ = await asyncio.wait({consumer, asyncio.create_task(stop.wait())},
                                     return_when=asyncio.FIRST_COMPLETED)
        if consumer in done and consumer.exception():
            raise consumer.exception()  # type: ignore[misc]
    finally:
        log.info("shutting_down")
        consumer.cancel()
        for t in tasks:
            t.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await consumer
        await source.close()
        with contextlib.suppress(Exception):
            await p.shutdown()  # label + close tracked tokens; unfinished paper trades are handled on next start
        await p.flush()
        server.close()
        await http.aclose()
        await rpc.aclose()
        if rugcheck:
            await rugcheck.aclose()
        await tg.aclose()
        log.info("final_metrics", **{k: v for k, v in METRICS.snapshot().items() if v is not None})
        await repo.close()


def cli() -> None:
    ap = argparse.ArgumentParser(description="Meme-coin analysis & Telegram alerts (never trades).")
    ap.add_argument("--duration", type=float, default=None, help="stop after N seconds (testing)")
    ap.add_argument("--force-disconnect-after", type=float, default=None,
                    help="close the websockets after N seconds to test reconnect")
    a = ap.parse_args()
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(amain(a.duration, a.force_disconnect_after))


if __name__ == "__main__":
    cli()
