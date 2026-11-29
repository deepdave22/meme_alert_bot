# Limitations: read this before trading on any alert

## The market
- **Most meme coins fail or rug, and most retail traders lose money.** A filter that keeps the "least bad" launches is still selecting from a population with negative expected value for the average participant.
- **Fast bots probably trade any signal this system finds.** Snipers act in the creation slot. This system decides at T+30s at the earliest, and you act manually after that.
- **Alerts arrive after the price has already moved.** All upside, downside, labels and paper trades are measured from the price at alert time, never from the launch price. Paper entries add a further configurable delay (10 s by default) plus slippage.

## The model and the numbers
- **Model quality depends on data collected here.** Early outputs are unvalidated. Rules mode is labelled `UNVALIDATED (rules-based)` and confidence is capped at LOW.
- **ML alerts stay off until validation passes.** The latest walk-forward run must beat both baselines on net paper PnL with a bootstrap CI lower bound above 0, and pass calibration checks, on at least 20,000 labelled tokens (configurable). Until then the daily report says "ML not validated: <reason>".
- **Up/downside ranges only appear when there is enough data.** They need at least `min_neighbors` similar past launches with completed labels. Until then the alert shows "n/a".
- **Paper results are modelled, not real.**
  - Fees are 1.25% per side, the rate observed on chain on 2026-11-28: 0.95% protocol plus 0.30% creator.
  - Slippage combines constant-product price impact with an extra 1%.
  - Each transaction has a fixed priority fee.
  - Real fills can be much worse during fast moves, and stop losses gap through.

## Data coverage (free sources only)
- **Trades come from the free public Solana RPC** (`logsSubscribe` on the pump.fun program).
  - It is rate-limited, offers no SLA, and can disconnect. Reconnect logic handles drops, but trades sent while disconnected are lost.
  - No backfill is attempted, because the public RPC rate-limits history calls.
- **PumpPortal's per-token trade stream is not used** because it is paid. PumpPortal is used only for free creations and migrations.
- **Curves quoted in a non-SOL token are not supported.** pump.fun now has curves quoted in other tokens. Their TradeEvent reports 0 for the SOL fields (6 of 44 mints in the 2026-11-28 sample). Those tokens are logged and then closed with `non_sol_quote_unsupported`.
- **About 30% of SOL-quoted trade events report `sol_amount = 0`.** The SOL leg is estimated from the curve price and flagged (`sol_estimated`).
- **Holder concentration comes from our own trade stream.** Tokens moved by plain transfers (airdrops, transfers to fresh wallets) are invisible to it. The public RPC returned HTTP 429 for `getTokenLargestAccounts`. RugCheck top-holder data is used as a cross-check.
- **Sellability is best-effort.** A simulated sell would need a signed transaction from a funded wallet, and this system holds no keys. Evidence used instead: no transfer-blocking Token-2022 extensions, and observed non-creator sells.
- **The funding-source cluster check is off by default** (`funding_check_enabled`), because it needs several RPC calls per wallet.
- **RugCheck reports fetched at T+30s are often incomplete.** Live reports showed `totalHolders: 1` and no risks, because RugCheck indexes new tokens late. Treat a clean RugCheck result at decision time as weak evidence.
- **RugCheck's full `/report` endpoint has no published schema.** Fields were verified against live responses and may change. The endpoint is free, but its rate limits are undocumented.
- **Metadata on `ipfs.io` currently returns HTTP 429.** Requests are rewritten to other public gateways, which may change.
- **The bonding-curve progress formula assumes the standard curve**: 793.1M real tokens at start, verified on chain on 2026-11-28. Non-standard curves would show the wrong progress.

## Not advice
This is analysis software, not financial advice. The optional India after-tax view is approximate and is not tax advice. You are responsible for your own taxes and compliance. The system never places trades, holds private keys or signs transactions.

## Mayhem Mode coins (added 2026-11-28)
- Pump.fun's Mayhem Mode agent is an experimental beta that trades opted-in coins fee-free for 24 hours. On the first live day it touched ~57% of new coins.
- These coins are **rejected** by the `curve` gate (`CURVE_MAYHEM_MODE`) and excluded from the kNN pool. The reason: the agent's flow is not organic demand, and the curve no longer follows constant-product, so our cost and label model doesn't apply. Set `gates.curve.reject_mayhem: false` to study them.
- The agent wallet list comes from pump.fun's docs and may change. As a backstop, any curve whose virtual SOL drops below `gates.curve.min_v_sol` (29.5) is rejected as `CURVE_NON_STANDARD`.
- Earlier data (before this gate) still contains Mayhem coins in features and labels. `train.py` results from that data are affected.

## Similar-launch ranges
- Ranges show "n/a" until the eligible pool is at least `knn_min_pool_factor × knn_neighbors` (2 × 200 = 400 labeled launches). With a smaller pool the k "nearest" neighbours are simply everyone, so every alert would show identical numbers. This happened on 2026-11-28.
- The kNN index and the labeled-token count refresh every `model.knn_reload_minutes` (10) of event time. Before this fix they were loaded once at startup, so the confidence line showed a stale count.

## SQLite under Docker Desktop (incident 2026-11-28)
- The DB used to sit on a `./data` bind mount. Reading it from Windows while the container was writing corrupted it ("database disk image is malformed"). The bot then crash-looped for about 37 h, 762 restarts, with no data collected.
- **Recovery:** `sqlite3 .recover` restored all tables. About 40 of 223k price snapshots and 6 of 182k trades were lost. The corrupt original is kept in `data/corrupt-2026-11-30/`.
- **Fix:**
  - Data now lives in the named Docker volume `mca-data`, on a Linux filesystem with working locks.
  - Scripts run inside the container (`docker compose exec mca …`).
  - The health check reads `/metrics` instead of the DB.
- **Still true:**
  - A crash-looping container cannot send the Telegram heartbeat, so watch `docker ps` for "Restarting".
  - Open paper trades for coins tracked in memory are lost on restart.
