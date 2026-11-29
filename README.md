# memecoin-alerts (mca)

This system watches every new **pump.fun** token on Solana and analyses each one in its first two minutes. It sends a Telegram alert only for the few that pass safety gates and score well. Each alert shows:
- a rug-risk score with its reasons
- an up/downside range (P10/P50/P90) taken from similar past launches
- an evidence-based confidence level
- a net-of-costs scalp estimate

**It never trades, holds keys or signs transactions.** `src/mca/executor.py` is a stub that raises `NotImplementedError` on purpose.

> Read [`docs/LIMITATIONS.md`](docs/LIMITATIONS.md) first. Early outputs are **UNVALIDATED (rules-based)** and confidence is capped at LOW until the ML model passes walk-forward validation.

Everything is free: no paid API, data provider or RPC is needed.

## Setup (under 10 minutes)

```bash
# 1. Install uv (https://docs.astral.sh/uv/), then:
uv sync                       # Python 3.11+, pinned deps from uv.lock
cp .env.example .env          # optional: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
uv run pytest                 # 55 tests

# 2. Run (Ctrl+C to stop)
uv run python -m mca.main
#    or with Docker:
docker compose up --build -d
```

**With Docker the data lives in the named volume `mca-data`, not in `./data`.** Run every script *inside* the
container, for example `docker compose exec mca uv run --no-dev python scripts/stats.py`. Never open the live
SQLite file from the host while the bot is running. On Docker Desktop, SQLite locking does not work across a
Windows bind mount, and doing this corrupted the DB once (2026-11-28; see LIMITATIONS).

Without Telegram credentials the bot runs in **dry-run**: alerts are written to `data/outbox.jsonl` and to the log instead of being sent.

To set up Telegram:
1. Create a bot with @BotFather.
2. Message the bot.
3. Open `https://api.telegram.org/bot<TOKEN>/getUpdates` to find your chat id.
4. Put the token and chat id in `.env`.
5. Restart and send `/test_alert`, or run `uv run python scripts/test_alert.py`.

## Architecture

```mermaid
flowchart LR
  subgraph free data sources
    A[Solana public RPC<br/>logsSubscribe pump.fun program] -->|TradeEvent / CreateEvent / CompleteEvent| M
    B[PumpPortal free WS<br/>subscribeNewToken / subscribeMigration] --> M
  end
  M[MergedSource<br/>dedupe · filter · bounded queue · ticks] --> R[(raw events JSONL<br/>replay/backtest)]
  M --> P[Pipeline<br/>event-time scheduler]
  P --> T[TokenTracker<br/>state machine + price path]
  P --> G[Gate pipeline<br/>local gates → RPC → RugCheck → metadata]
  P --> F[Features T+15/30/60/120s]
  F --> S[Scorer<br/>rules v0 · kNN similar launches · ML if validated]
  S --> C[Confidence<br/>evidence-based]
  C --> AL[Telegram alert + buttons]
  AL --> PT[Paper trade<br/>fees · slippage · TP/SL/time]
  T --> L[Labels 5/15/30m<br/>from entry price]
  P --> DB[(SQLite WAL<br/>repository layer)]
  DB --> TR[train.py / backtest.py<br/>walk-forward + baselines]
```

**State machine** per token: `NEW → OBSERVING → SCORED → (ALERTED | IGNORED | REJECTED) → TRACKING_OUTCOME → CLOSED`. Every token is logged and labelled, including rejected and ignored ones, so the dataset has no selection bias.

**Determinism:** all logic runs on event time. Timers fire on `Tick` events, so replaying the recorded `data/raw/events-*.jsonl` reproduces the same decisions, alerts and paper trades (`scripts/backtest.py` checks this).

## What was verified against live APIs (2026-11-28)

| Assumption in the spec | Reality, and what the code does |
|---|---|
| PumpPortal `subscribeTokenTrade` for trades | **Paid.** It needs a key funded with ≥0.02 SOL and costs 0.01 SOL per 10k messages. Creations and migrations are free and used. Trades come from the **free** public RPC `logsSubscribe` on the pump.fun program `6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P`, with Anchor events decoded locally. Decoded token amounts matched `getTransaction` balance deltas exactly. |
| pump.fun fee 1% per side | Observed **0.95% protocol + 0.30% creator = 1.25% per side**, now the default. |
| Supply 1B | Some pump tokens have **2B** supply. Supply is read from the mint account. |
| Holder concentration via RPC | `getTokenLargestAccounts` returned HTTP 429 on the public RPC, so concentration is computed from our own trade stream. RugCheck is the cross-check. |
| Metadata from the URI | `ipfs.io` / `dweb.link` / `w3s.link` return 429. Requests are rewritten to Pinata or 4everland gateways (configurable). |
| Every curve is SOL-quoted | Some curves use another quote token (SOL fields = 0). Those tokens are logged, then closed as `non_sol_quote_unsupported`. |
| Every trade is organic | **~57% of new coins are Mayhem Mode coins.** Pump.fun's own fee-free AI agent (`BwWK17cb…de6s`, listed on pump.fun/docs/mayhem-mode) trades them for 24h and moves virtual SOL reserves outside constant-product: one coin went from 30 to ~3 virtual SOL in 60 s. The `curve` gate rejects them and they are kept out of the similar-launches pool. On the other coins, all 37,750 recorded trades held the constant-product invariant and virtual SOL never fell below 30. |
| `getTransaction` defaults | `maxSupportedTransactionVersion` must be **1**. |
| RugCheck schema | `/report/summary` is documented. `/report` has no schema, so only observed fields are used. Both are public and need no key. |

The sell-path simulation, funding-source clustering and RugCheck rate limits could not be fully verified. They are best-effort or behind flags: see LIMITATIONS.

## How to read an alert

```
🪙 $SYMBOL · age 45s · price 0.000000032 SOL · mcap ~32 SOL
🧪 Mode: UNVALIDATED (rules-based)   |   Confidence: LOW
rules mode; ML not validated (no model trained yet)          ← why the confidence is what it is
⚠️ Rug-risk score: 38/100 (insider supply 9% · creator holds 3% · 2 early snipers)
✅ Gates: 8/8 passed · ⚠️ missing data: rugcheck              ← degraded gates are named
📈 Upside (next 15m): likely +25% · P90 +140%                ← P50 / P90 of max return of similar launches
📉 Downside (next 15m): likely −30% · P90 −85%               ← P50 / worst-decile drawdown
🎯 P(+30% before −20%): 31%
💸 Est. net of costs @ TP+30/SL−20/10m: −1.2% expected        ← after fees, slippage, priority fees
Similar past launches: 212 · median +18% · 31% rugged
Why alert: 41 unique buyers in 30s, buy/sell 3.1, net flow +6.2 SOL
[DexScreener] [Pump.fun] [RugCheck] [Solscan]
[👍 Good call] [👎 Bad call] [🔇 Mute creator]
```

How to interpret it:
- **Rug-risk score / Rug risk.** In rules mode this is a weighted 0–100 score, not a probability. It becomes a calibrated probability (%) only in validated ML mode.
- **Up/downside.** These ranges show "n/a" until at least `confidence.min_neighbors` similar launches have completed labels.
- **Follow-ups.** At T+5 and T+15 minutes the bot replies to the alert with the realized outcome, measured from the alert price.
- **Buttons.** 👍/👎 write to the `feedback` table, and 🔇 adds the creator to the blocklist.

## Telegram commands

Only `TELEGRAM_CHAT_ID` may issue commands.

| Command | What it does |
|---|---|
| `/status` | uptime, stream health, launches, queue depth, drops, gate latency |
| `/stats` | last-24h alerts, paper PnL net of costs, rules-score calibration, ML status |
| `/pause`, `/resume` | stop or resume alerts. Ingestion and logging continue |
| `/threshold <path> <value>` | runtime override, e.g. `/threshold rules_v0.alert_min_opportunity 65` |
| `/top` | best open (not alerted) candidates |
| `/lastrejects` | recent rejections with gate and reason |
| `/test_alert` | sends a clearly labelled test alert |

Heartbeat: if no launches are ingested for `alerts.heartbeat_minutes`, you get a "stream down?" message.

## Scripts

| Script | Purpose |
|---|---|
| `scripts/stats.py` | table counts, launches/hour (p50), token states |
| `scripts/gate_report.py` | % rejected per gate, top reasons, degraded rates, gate latency p50/p95 |
| `scripts/replay.py <events.jsonl> --gates-from data/mca.sqlite3` | replay recorded events through the same pipeline |
| `scripts/backtest.py` | replays twice, asserts a deterministic digest, prints the paper summary |
| `scripts/train.py` | walk-forward training and validation, registers `model_runs` and artifacts |
| `scripts/daily_report.py [--send]` | daily report to file (and Telegram) |
| `scripts/add_smart_wallets.py` | grow the smart-wallet list from your 👍 feedback or your own history |
| `scripts/health.py` | checks `/metrics` + DB freshness. Exit 1 if unhealthy (used by the Docker healthcheck) |
| `scripts/record_events.py` | record raw payloads to refresh parser fixtures |
| `scripts/fetch_gate_fixtures.py <mint>` | save real RPC/RugCheck responses as fixtures |

Metrics are served at `http://127.0.0.1:9108/metrics` and a summary is logged every 60 s. They cover:
- events per source
- reconnects
- queue depth and drops
- gate latency
- HTTP latency and errors
- breaker opens
- alerts

## Configuration reference (`config.yaml`)

All thresholds live in `config.yaml`. Secrets live only in `.env`.

| Section | Key settings |
|---|---|
| `ingest` | websocket URLs, queue size, dedupe size, backoff, idle timeout, tick interval |
| `tracking` | `max_tracked_mints` (300), `max_track_minutes` (60), `dead_after_minutes` (10), snapshot grid |
| `storage` | DB path, raw-event recording, retention of **unlabelled** raw trades (labelled rows are never deleted) |
| `rpc` / `rugcheck` | URLs, timeouts, rate limits, circuit breaker |
| `gates.*` | per-gate `enabled` flag and thresholds (see `safety/gates.py` docstrings) |
| `decision` | snapshot offsets, decision offsets (first qualifying wins), gate latency budget |
| `rules_v0` | alert thresholds, opportunity/rug weights and normalisers (formula in `scoring/rules_v0.py`) |
| `labels` | horizons, rug definition, TP/SL pairs |
| `paper` | size, entry delay, TP/SL/time stop, fees, priority fee, slippage, India tax view |
| `alerts` | max per hour, heartbeat, follow-ups, dry-run outbox |
| `model` | `ml_alerts_enabled` (false), seed, quantiles, folds, embargo, bootstrap, kNN k |
| `confidence` | `min_total_labeled_tokens`, `min_neighbors`, `max_ece`, `min_bucket_samples` |

## Extending

**Adding a gate:**
1. Subclass `Gate` in `safety/gates.py`. Set `name` and `network`, and implement `check(ctx) -> GateResult`.
2. Add a config model in `config.py` under `GatesCfg`, plus thresholds in `config.yaml`.
3. Add it to `build_gates()` in cost order (local gates before network gates).
4. Write tests with a real fixture: one good coin and one bad coin.

**Adding a feature:**
1. Compute it in `features/builder.py` using only `_trades_upto(rec, ts)` data.
2. Add it to `NUMERIC_FEATURES` in `scoring/dataset.py` to use it in ML.
3. Document it in `docs/FEATURES.md`.
4. Extend the leakage test if it uses a new data source.

## ML (phase 4)

`scripts/train.py` trains LightGBM quantile models (P10/P50/P90) for 15 m max return and max drawdown, plus isotonic-calibrated rug and TP-before-SL classifiers.

How it validates:
- **Walk-forward:** time-ordered folds with an embargo equal to the label horizon, never random.
- **Metrics reported:** pinball loss, coverage, AUC/PR-AUC, ECE with a reliability curve, precision@top-k, and net paper PnL with bootstrap CIs.
- **Baselines it must beat:** (1) alert on everything that passes the gates, and (2) rules v0.

ML alerts are used only if the latest run passes the validation gate **and** `model.ml_alerts_enabled: true`. Every run is stored in `model_runs`, with:
- the data range
- the metrics
- the config hash
- the seed
- the artifact path
