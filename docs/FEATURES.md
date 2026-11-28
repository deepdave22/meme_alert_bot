# Features (`features/builder.py`)

Snapshots are taken at T+15s, 30s, 60s and 120s after creation, as set by `decision.snapshots_s`. Every feature uses only trades with `ts ≤ created_ts + T`. `tests/test_features_labels.py::test_leakage_*` asserts this.

| Feature | Definition |
|---|---|
| `n_buys`, `n_sells`, `n_trades` | counts of curve trades |
| `buy_sell_ratio` | n_buys / max(n_sells, 1) |
| `volume_sol` | Σ SOL leg of all trades. Some legs are estimated, see `sol_estimated_share` |
| `net_sol_flow` | Σ buy SOL − Σ sell SOL |
| `trade_rate` | trades per second since creation |
| `unique_buyers`, `unique_sellers` | distinct wallets |
| `new_buyers_last_15s` | buyers whose first buy falls in the last 15 s (growth) |
| `repeat_buyer_share` | share of buyers with more than one buy |
| `price_sol`, `price_change` | last price; last / first trade price − 1 |
| `max_drawdown_so_far` | worst fall from the running peak so far |
| `volatility` | RMS of trade-to-trade log returns |
| `curve_progress` | % of the 793.1M real tokens sold |
| `mcap_sol` | price × supply. Supply is read from the mint: some pump tokens have 2B, not 1B |
| `creator_initial_buy_pct` | creator's creation-slot buy as % of supply, or PumpPortal's `initialBuy` |
| `creator_sells`, `creator_sold_pct_of_bought` | creator selling so far |
| `creator_prior_launches`, `creator_rug_rate` | from our DB, using only labels whose window ended before this launch |
| `top1_pct`, `top5_pct`, `top10_pct`, `creator_pct`, `holders` | trade-derived balances as % of supply |
| `insider_supply_pct` | % of supply held by the creator plus snipers (first buy within `early_slots` of the first slot) |
| `sniper_count`, `same_slot_buyers`, `bundler_share` | early-buyer heuristics |
| `round_trip_wallets`, `volume_per_wallet_sol` | wash-trading heuristics |
| `smart_wallet_count`, `smart_wallet_buy_share` | buys from the `smart_wallets` table, which starts empty (`scripts/add_smart_wallets.py`) |
| `hour_utc`, `dow` | time regime |
| `launch_rate_1h`, `graduation_rate_1h` | market regime. Missing until about 1 h of history exists |
| `rugcheck_score`, `rugcheck_danger`, `meta_has_image`, `meta_has_socials`, `duplicate_names` | network-derived. Present only if fetched at or before T |
| `sol_estimated_share` | share of trades whose SOL leg was estimated (data quality) |
| `data_complete` | all key features present (feeds the confidence logic) |

The `missing` column lists every feature that was unavailable for that snapshot.

## Labels (`scoring/labels.py`)

Labels cover horizons of 5, 15 and 30 minutes and are measured from the **entry price**: the price at entry time, never the launch price.
- `max_return`, `max_drawdown`, `final_return`
- `rugged`: a fall of at least 80% from the peak, OR insiders selling at least 50% of their holdings while the price falls at least 50%
- `tp_before_sl` for each pair in `labels.tp_sl_pairs`

Entries are recorded at every decision snapshot (`snap30`, `snap60`, `snap120`) for every token, including rejected and ignored ones, to avoid selection bias. Alerted tokens also get an `alert` entry. `complete=False` means the horizon extended past the data. Training uses complete labels only.
