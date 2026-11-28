"""One-off: find pump.fun anchor event discriminators in recorded logsNotification data."""
import base64, hashlib, json, sys, struct, time
from collections import Counter
import base58

PUMP = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
names = ["TradeEvent", "CreateEvent", "CompleteEvent", "SetParamsEvent", "CreateV2Event", "CompletePumpAmmMigrationEvent", "ExtendAccountEvent", "CollectCreatorFeeEvent"]
disc = {hashlib.sha256(f"event:{n}".encode()).digest()[:8]: n for n in names}

cnt = Counter(); samples = {}
for line in open(sys.argv[1], encoding="utf-8"):
    m = json.loads(line)
    if m.get("method") != "logsNotification":
        continue
    v = m["params"]["result"]["value"]
    if v["err"]:
        cnt["ERR_TX"] += 1; continue
    stack = []
    for l in v["logs"]:
        if l.startswith("Program ") and " invoke [" in l:
            stack.append(l.split()[1])
        elif l.startswith("Program ") and (l.endswith(" success") or " failed" in l):
            if stack: stack.pop()
        elif l.startswith("Program data: ") and stack and stack[-1] == PUMP:
            b = base64.b64decode(l[len("Program data: "):])
            n = disc.get(b[:8], "UNKNOWN:" + b[:8].hex())
            cnt[n] += 1
            samples.setdefault(n, (v["signature"], b))
print(cnt.most_common())
sig, b = samples["TradeEvent"]
o = 8
mint = base58.b58encode(b[o:o+32]).decode(); o += 32
sol, tok = struct.unpack_from("<QQ", b, o); o += 16
is_buy = b[o]; o += 1
user = base58.b58encode(b[o:o+32]).decode(); o += 32
ts, vsol, vtok, rsol, rtok = struct.unpack_from("<qQQQQ", b, o)
print("TRADE", sig, mint, "sol", sol/1e9, "tok", tok/1e6, "buy", is_buy, "user", user, "ts", ts, "now", int(time.time()), "vsol", vsol/1e9, "vtok", vtok/1e6, "price_sol", (vsol/1e9)/(vtok/1e6), "len", len(b))
if "CreateEvent" in samples or "CreateV2Event" in samples:
    k = "CreateEvent" if "CreateEvent" in samples else "CreateV2Event"
    sig, b = samples[k]
    print("CREATE", k, sig, len(b), b[8:120])
