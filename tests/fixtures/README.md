# Test fixtures: real recorded payloads

All files were recorded from the live free APIs on 2026-11-28 unless noted.

| Path | Source | Notes |
|---|---|---|
| `solana_logs/logs_sample.jsonl` | public RPC `logsSubscribe` (pump.fun program `6EF8rrec…F6P`), `confirmed` | 458 notifications cut from a 40 s capture: both creates, their trades, 300 other trades, 5 failed txs. Trimmed by `scripts/probes/trim_logs_fixture.py`. |
| `pumpportal/creates_and_acks.jsonl` | `wss://pumpportal.fun/api/data`, no key | Subscription acks, 2 creates, and the refusal of `subscribeTokenTrade` without a funded key |
| `pumpportal/migrations_probe.jsonl` | same, `subscribeMigration` | 9 real `txType: "migrate"` events (`pool`: `pump-amm`, `raydium-cpmm`) |
| `rpc/mint_*.json` | `getAccountInfo` jsonParsed | pump.fun mints (Token-2022, no authorities); USDC (`EPjF…`, active mint and freeze authority) and PYUSD (`2b1k…`, Token-2022 transfer fee, permanent delegate and hook) are real known-bad examples for the authority gate |
| `rpc/largest_*.json` | `getTokenLargestAccounts` | All returned **HTTP 429** on the public RPC. Kept as evidence for why holder concentration is computed from trades. |
| `rugcheck/summary_*.json`, `report_*.json` | `api.rugcheck.xyz/v1/tokens/{mint}/report[/summary]` | Public, no key. `/report` has no swagger schema, so the parser only uses observed fields. |
| `metadata/*.json` | token metadata URIs | `ipfsio_429_body.txt` is the HTTP 429 body from ipfs.io, which is why the gateway rewrite exists |

Tests that need a "bad" variant use a modified copy of a real payload, and the test says so in a comment.
