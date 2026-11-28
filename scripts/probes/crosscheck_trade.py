"""One-off: verify decoded TradeEvent fields against getTransaction balance deltas, and curve account layout."""
import base64, hashlib, json, struct, sys
import base58, httpx

PUMP = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
RPC = "https://api.mainnet-beta.solana.com"
TD = hashlib.sha256(b"event:TradeEvent").digest()[:8]

def rpc(method, params):
    r = httpx.post(RPC, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=20)
    j = r.json()
    if "result" not in j: print("RPC ERR", method, j); return None
    return j["result"]

def trades(path, limit):
    out = []
    for line in open(path, encoding="utf-8"):
        m = json.loads(line)
        if m.get("method") != "logsNotification": continue
        v = m["params"]["result"]["value"]
        if v["err"]: continue
        for l in v["logs"]:
            if l.startswith("Program data: "):
                b = base64.b64decode(l[14:])
                if b[:8] == TD:
                    out.append((v["signature"], b)); break
        if len(out) >= limit: break
    return out

for sig, b in trades(sys.argv[1], 3):
    mint = base58.b58encode(b[8:40]).decode()
    sol, tok = struct.unpack_from("<QQ", b, 40); isb = b[56]
    user = base58.b58encode(b[57:89]).decode()
    tx = rpc("getTransaction", [sig, {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 1, "commitment": "confirmed"}])
    if tx is None: print("tx not found", sig); continue
    meta = tx["meta"]
    def bal(lst):
        return sum(float(x["uiTokenAmount"]["amount"]) for x in lst if x["mint"] == mint and x.get("owner") == user)
    dtok = bal(meta["postTokenBalances"]) - bal(meta["preTokenBalances"])
    keys = [k["pubkey"] for k in tx["transaction"]["message"]["accountKeys"]]
    i = keys.index(user) if user in keys else None
    dsol = (meta["postBalances"][i] - meta["preBalances"][i]) if i is not None else None
    print(f"{sig[:12]} buy={isb} event_tok={tok} tx_dtok={dtok:.0f} event_sol={sol} user_dsol={dsol} fee={meta['fee']}")

# curve account layout check
acc = sys.argv[2]
d = base64.b64decode(rpc("getAccountInfo", [acc, {"encoding": "base64"}])["value"]["data"][0])
vtok, vsol, rtok, rsol, supply = struct.unpack_from("<QQQQQ", d, 8)
complete = d[48]; creator = base58.b58encode(d[49:81]).decode()
print("curve len", len(d), "vtok", vtok/1e6, "vsol", vsol/1e9, "rtok", rtok/1e6, "rsol", rsol/1e9, "supply", supply/1e6, "complete", complete, "creator", creator)
