"""One-off probe: can the free public Solana RPC websocket stream pump.fun program logs?"""
import asyncio, json, sys, time
import websockets

PUMP = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
URL = sys.argv[1] if len(sys.argv) > 1 else "wss://api.mainnet-beta.solana.com"
OUT = sys.argv[2]
DUR = float(sys.argv[3]) if len(sys.argv) > 3 else 30

async def main() -> None:
    n = 0
    t0 = time.time()
    async with websockets.connect(URL, max_size=2**24) as ws:
        await ws.send(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "logsSubscribe",
                                  "params": [{"mentions": [PUMP]}, {"commitment": "confirmed"}]}))
        with open(OUT, "w", encoding="utf-8") as f:
            while time.time() - t0 < DUR:
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=5)
                except asyncio.TimeoutError:
                    continue
                f.write(raw if isinstance(raw, str) else raw.decode() )
                f.write("\n")
                n += 1
    print("messages", n, "in", round(time.time() - t0), "s")

asyncio.run(main())
