# Architecture

## Components

```
miner (patched scruple)
        |
        | JSON-RPC over HTTP(S): get_block_template / submit_block
        v
pool.py (this repo)  --->  Scruple full node (localhost RPC)
        |                         |
        | SQLite                  | consensus blocks
        v                         v
  pool.db, payouts          Scruple chain
        |
        | /api/stats, /api/miner, /api/history
        v
  static XSL site (nginx)
```

## Share protocol

The pool serves a normal Scruple block template plus an extra
`share_target_hex` that is 256x easier than the consensus target.

The patched miner:

1. requests `get_block_template` with the pool address
2. mines the block header against `share_target_hex` if present, otherwise the
   header's consensus target
3. submits `{block_hex, address}` on a share
4. treats `{block:false}` as an accepted share; `{block:true}` as a block

The pool verifies every submission with `xsl-verify` (RandomX), **checks that
the submitted header's `target_bits` equals the cached pool template's target**,
records the share at the miner's fixed `--to` address using the pool's share
target (network target x256), and only forwards consensus-valid blocks to the
node. A mismatched target is rejected before any share is recorded.

The HTTP JSON-RPC endpoint is a whitelist: `get_block_template`, `submit_block`
and `info`. It is not a generic pass-through to the node RPC. `/admin` requires
`XSL_ADMIN_TOKEN` and an `X-Admin-Token` header; it is never proxied publicly.

## Accounting

- `shares`: address, timestamp, height, work, hash, block flag
- `miners`: address, first/last seen, counters
- `blocks`: found height/hash/finder/credited
- `balances`: aggregate pending grains per address
- `credits`: per-block-credit rows with `block_height` and `mature_height`
- `payout_runs`: payout batch state (`prepared`, `broadcast`, `confirmed`, `uncertain`, `failed`)
- `payouts`: confirmed sends
- PPLNS: last 2 hours of work (`PPLNS_WINDOW_SECS`); block reward 1 XSL;
  `FEE_PERCENT` (0% promo); the distributable share is credited to the window
- Grains: 1 XSL = 100,000,000 grains

## Payouts

A thread runs every hour. The next check is persisted in `meta`, so a restart
keeps the countdown and does not trigger an immediate payout. At the check it
reads only `credits` whose `mature_height` (block height + 24) has been reached,
selects the oldest credits until the global `spendable - reserve` budget is used,
groups them by address, splits into batches of at most
`XSL_PAYOUT_MAX_ADDRESSES` addresses, creates a `payout_runs` row per batch, and
assigns the selected credits to that run. It broadcasts one multi-recipient
transaction per batch and records the txid. A separate confirmation thread scans
new blocks for the txid; only then are the credits marked paid, balances
subtracted and `payouts` rows written. New immature credits do not block older
matured credits. A prepared run left by a crash becomes `uncertain` and is not
auto-retried. `next_payout_ts` is the next check; `payout_eta_ts` is diagnostic.

## Hashrate history

- A sampler every 60 seconds records network hashrate (difficulty-implied,
  `work / 300`) and pool hashrate (last 600 seconds of share work / 600).
- On startup, the pool backfills ~300 recent block headers via `get_headers`,
  using the same `work / 300` metric.
- `/api/history?hours=24` returns points for the SVG chart.
- The chart uses two independent Y scales on the pool page: network (black)
  and pool (green dashed), so the smaller pool line stays readable.

## Trust boundaries

- Miner -> pool: untrusted network input; every share is verified and the header target must match the cached template
- Miner -> pool transport: optional TLS (rustls clients); plain 8080 is only a compatibility fallback
- Pool -> node: localhost RPC with the node cookie; never expose the cookie
- Pool -> wallet: hot wallet with a passphrase file; full host compromise is
  equivalent to wallet compromise
- Frontend -> API: read-only stats and miner lookup; no wallet operations
