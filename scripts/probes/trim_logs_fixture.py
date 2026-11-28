"""One-off: shrink the big logs probe into a compact real fixture."""
import json, sys
sys.path.insert(0, "src")
from mca.ingest import pump_decoder as pd

src, dst = sys.argv[1], sys.argv[2]
keep, trades, errs = [], 0, 0
create_mints = set()
lines = [json.loads(l) for l in open(src, encoding="utf-8")]
for m in lines:
    if m.get("method") != "logsNotification":
        continue
    v = m["params"]["result"]["value"]
    if v["err"] is not None:
        if errs < 5:
            keep.append(m); errs += 1
        continue
    kinds = [b[:8] for b in pd.iter_program_data(v["logs"])]
    if pd.CREATE_EVENT_DISC in kinds or pd.COMPLETE_EVENT_DISC in kinds:
        keep.append(m)
        for b in pd.iter_program_data(v["logs"]):
            if b[:8] == pd.CREATE_EVENT_DISC:
                create_mints.add(pd.decode_create(b).mint)
for m in lines:  # trades of created mints + a sample of others
    if m.get("method") != "logsNotification" or m["params"]["result"]["value"]["err"] is not None or m in keep:
        continue
    pl = pd.iter_program_data(m["params"]["result"]["value"]["logs"])
    mints = {pd.decode_trade(b).mint for b in pl if b[:8] == pd.TRADE_EVENT_DISC}
    if mints & create_mints or (mints and trades < 300):
        keep.append(m); trades += 1
with open(dst, "w", encoding="utf-8") as f:
    for m in keep:
        f.write(json.dumps(m) + "\n")
print("kept", len(keep), "creates for", len(create_mints), "trade notifs", trades)
