"""One-off probe: record PumpPortal migration messages (free) for N seconds."""
import asyncio, json, sys, time
import websockets

async def main(out: str, dur: float) -> None:
    t0 = time.time()
    async with websockets.connect("wss://pumpportal.fun/api/data") as ws:
        await ws.send(json.dumps({"method": "subscribeMigration"}))
        with open(out, "w", encoding="utf-8") as f:
            while time.time() - t0 < dur:
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=10)
                except asyncio.TimeoutError:
                    continue
                f.write(json.dumps({"recv_ts": time.time(), "raw": json.loads(raw)}) + "\n")
                f.flush()

asyncio.run(main(sys.argv[1], float(sys.argv[2])))
