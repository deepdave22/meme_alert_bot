"""One-off probe: what does the free PumpPortal stream actually send (no API key)?"""
import asyncio, json, sys, time
import websockets

OUT = sys.argv[1]
DUR = float(sys.argv[2]) if len(sys.argv) > 2 else 60

async def main() -> None:
    t0 = time.time()
    n = 0
    trade_tried = False
    async with websockets.connect("wss://pumpportal.fun/api/data", max_size=2**22) as ws:
        await ws.send(json.dumps({"method": "subscribeNewToken"}))
        await ws.send(json.dumps({"method": "subscribeMigration"}))
        with open(OUT, "w", encoding="utf-8") as f:
            while time.time() - t0 < DUR:
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=5)
                except asyncio.TimeoutError:
                    continue
                f.write(json.dumps({"recv_ts": time.time(), "raw": json.loads(raw)}) + "\n")
                n += 1
                msg = json.loads(raw)
                if not trade_tried and isinstance(msg, dict) and msg.get("mint"):
                    trade_tried = True
                    await ws.send(json.dumps({"method": "subscribeTokenTrade", "keys": [msg["mint"]]}))
    print("messages", n)

asyncio.run(main())
