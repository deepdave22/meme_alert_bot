"""Health check: queries the running app's /metrics endpoint (stream status + last launch time).
Exit code 1 if unhealthy.

It deliberately does not open the SQLite DB: on a Windows bind mount (docker compose on Docker Desktop)
SQLite cannot share the file between processes while the app is writing ("unable to open database file").

Usage: uv run python scripts/health.py [--port 9108] [--max-quiet-min 10]
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time

import httpx


async def main(port: int, max_quiet_min: float) -> int:
    ok = True
    m: dict[str, str] = {}
    try:
        r = httpx.get(f"http://127.0.0.1:{port}/metrics", timeout=5)
        m = dict(line.split(" ", 1) for line in r.text.strip().splitlines())
        for k in ("mca_ws_connected_solana_logs", "mca_ws_connected_pumpportal"):
            print(f"{k} = {m.get(k)}")
            ok &= m.get(k) == "1"
        print("queue_depth =", m.get("mca_queue_depth"), " dropped =", m.get("mca_events_dropped", "0"))
    except httpx.HTTPError as e:
        print("metrics endpoint unreachable:", type(e).__name__)
        ok = False
    last = float(m["mca_last_launch_ts"]) if "mca_last_launch_ts" in m else None
    quiet = (time.time() - last) / 60 if last else None
    print(f"last launch {quiet:.1f} min ago" if quiet is not None else "no launch seen yet")
    ok &= quiet is not None and quiet < max_quiet_min
    print("HEALTHY" if ok else "UNHEALTHY")
    return 0 if ok else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=9108)
    ap.add_argument("--max-quiet-min", type=float, default=10)
    a = ap.parse_args()
    sys.exit(asyncio.run(main(a.port, a.max_quiet_min)))
