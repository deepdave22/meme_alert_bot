"""Fetch REAL responses from free APIs for given mints and save them as test fixtures.

Usage: uv run python scripts/fetch_gate_fixtures.py <mint> [<mint> ...]
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import httpx

RPC = "https://api.mainnet-beta.solana.com"
FIX = Path(__file__).resolve().parent.parent / "tests" / "fixtures"


def rpc(c: httpx.Client, method: str, params: list) -> dict:
    return c.post(RPC, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).json()


def main(mints: list[str]) -> None:
    with httpx.Client(timeout=20, follow_redirects=True) as c:
        for m in mints:
            acc = rpc(c, "getAccountInfo", [m, {"encoding": "jsonParsed"}])
            (FIX / "rpc" / f"mint_{m}.json").write_text(json.dumps(acc, indent=1))
            la = rpc(c, "getTokenLargestAccounts", [m])
            (FIX / "rpc" / f"largest_{m}.json").write_text(json.dumps(la, indent=1))
            owners = [x["address"] for x in (la.get("result") or {}).get("value", [])][:20]
            if owners:
                ma = rpc(c, "getMultipleAccounts", [owners, {"encoding": "jsonParsed"}])
                (FIX / "rpc" / f"holders_{m}.json").write_text(json.dumps(ma, indent=1))
            for kind, url in [("summary", f"https://api.rugcheck.xyz/v1/tokens/{m}/report/summary"),
                              ("report", f"https://api.rugcheck.xyz/v1/tokens/{m}/report")]:
                r = c.get(url)
                (FIX / "rugcheck" / f"{kind}_{m}.json").write_text(
                    json.dumps({"status": r.status_code, "body": r.json() if r.headers.get("content-type", "").startswith("application/json") else r.text[:2000]}, indent=1))
                time.sleep(1.5)
            print("saved", m)


if __name__ == "__main__":
    main(sys.argv[1:])
