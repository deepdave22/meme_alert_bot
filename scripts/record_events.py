"""Record RAW websocket payloads (PumpPortal free stream + Solana pump.fun logs) for N seconds.

Used to refresh parser fixtures when the upstream format changes.
Usage: uv run python scripts/record_events.py --seconds 120 --out tests/fixtures/live
Writes pumpportal.jsonl and solana_logs.jsonl ({"recv_ts":..., "raw": <message>} per line).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from pathlib import Path

import websockets
from _common import ROOT  # noqa: F401

from mca.ingest.pump_decoder import PUMP_PROGRAM_ID


async def record(url: str, subs: list[dict[str, object]], out: Path, seconds: float, max_lines: int) -> int:
    n = 0
    t0 = time.time()
    async with websockets.connect(url, max_size=2**24) as ws:
        for s in subs:
            await ws.send(json.dumps(s))
        with out.open("w", encoding="utf-8") as f:
            while time.time() - t0 < seconds and n < max_lines:
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=5)
                except TimeoutError:
                    continue
                f.write(json.dumps({"recv_ts": time.time(), "raw": json.loads(raw)}) + "\n")
                n += 1
    return n


async def main(seconds: float, out_dir: str, max_lines: int) -> None:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    pp, sl = await asyncio.gather(
        record("wss://pumpportal.fun/api/data", [{"method": "subscribeNewToken"}, {"method": "subscribeMigration"}],
               out / "pumpportal.jsonl", seconds, max_lines),
        record("wss://api.mainnet-beta.solana.com",
               [{"jsonrpc": "2.0", "id": 1, "method": "logsSubscribe",
                 "params": [{"mentions": [PUMP_PROGRAM_ID]}, {"commitment": "confirmed"}]}],
               out / "solana_logs.jsonl", seconds, max_lines))
    print(f"pumpportal={pp} solana_logs={sl} -> {out}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=120)
    ap.add_argument("--out", default="tests/fixtures/live")
    ap.add_argument("--max-lines", type=int, default=100000)
    a = ap.parse_args()
    asyncio.run(main(a.seconds, a.out, a.max_lines))
