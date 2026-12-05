# Architecture

## Components

```
miner (patched scruple)
        |
        | JSON-RPC over HTTP: get_block_template / submit_block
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
and `info`. It is not a generic pass-through to the node RPC. `/admin` is
localhost-only.

## Accounting

- `shares`: address, timestamp, height, work, hash, block flag
- `miners`: address, first/last seen, counters
- `blocks`: found height/hash/finder/credited
- `balances`: aggregate pending grains per address
- `credits`: per-block-credit rows with `block_height` and `mature_height`
- `payouts`: successful sends
- PPLNS: last 6 hours of work; block reward 1 XSL; 1% fee; 99% credited to
  the PPLNS window
- Grains: 1 XSL = 100,000,000 grains

## Payouts

A thread runs every hour. The next check is persisted in `meta`, so a restart
keeps the countdown and does not trigger an immediate payout. At the check it
reads only `credits` whose `mature_height` (block height + 24) has been reached,
groups them by address, sends one multi-recipient transaction for all addresses
at or above 0.01 XSL, marks exactly those credit rows paid, subtracts their
amounts from `balances`, and records one `payouts` row per address. New immature
credits do not block older matured credits. `next_payout_ts` is the next check;
`payout_eta_ts` is diagnostic.

## Hashrate history

- A sampler every 60 seconds records network hashrate (difficulty-implied,
  `work / 300`) and pool hashrate (last 600 seconds of share work / 600).
- On startup, the pool backfills ~300 recent block headers via `get_headers`,
  using the same `work / 300` metric.
- `/api/history?hours=24` returns points for the SVG chart.
- The chart uses two independent Y scales on the pool page: network (black)
  and pool (green dashed), so the smaller pool line stays readable.

## Trust boundaries

- Miner -> pool: untrusted network input; every share is verified
- Pool -> node: localhost RPC with the node cookie; never expose the cookie
- Pool -> wallet: hot wallet with a passphrase file; full host compromise is
  equivalent to wallet compromise
- Frontend -> API: read-only stats and miner lookup; no wallet operations
