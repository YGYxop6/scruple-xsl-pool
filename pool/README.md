# Pool server

`pool.py` is a single-file Python 3 pool server with SQLite accounting.

## What it does

- Serves the Scruple node JSON-RPC shape at `/` for the patched miner:
  - `get_block_template` with the pool payout address and `share_target_hex`
  - `submit_block` with the miner's fixed `--to` address
  - `info`
- Verifies shares with the `xsl-verify` helper using RandomX
- Records shares, miners, blocks, balances and payouts in SQLite
- Credits a found block's distributable share (`FEE_PERCENT`, currently 0% promo) to the PPLNS window
- Runs a payout thread every hour; creates `payout_runs`, broadcasts, and only marks credits paid after the txid is confirmed in a block
- Splits payouts into batches of `XSL_PAYOUT_MAX_ADDRESSES` addresses (default 100)
- Optional TLS listener on `XSL_TLS_PORT` using `XSL_TLS_CERT` / `XSL_TLS_KEY`
- Exposes:
  - `/api/stats`
  - `/api/miner?address=...`
  - `/api/history?hours=24`
  - `/health`
  - `/miner` and `/miner-windows` if package paths exist
  - `/admin` minimal dashboard
- Samples network/pool hashrate once a minute and backfills network history
  from recent block headers on startup

## Run

```bash
cp pool/config.example.env /etc/xsl-pool.env
chmod 600 /etc/xsl-pool.env
# edit paths/addresses
sudo -u xsl env $(grep -v '^#' /etc/xsl-pool.env | xargs) python3 /opt/xsl-pool/pool.py
```

Or install the example systemd unit in `pool/systemd/`.

## Configuration

All settings are environment variables; see `config.example.env`. `XSL_VERIFY_WORKERS` (default 1) sets how many `xsl-verify` subprocesses run concurrently; raise it on multi-core hosts.

The wallet passphrase is **not** stored in the env file. Put it in a file
readable only by the pool user and point `XSL_POOL_WALLET_PASS_FILE` at it.

## Database

SQLite WAL at `XSL_POOL_DB`. Tables:

- `shares` — every accepted share
- `miners` — address, first/last seen
- `blocks` — found blocks and credited grains
- `balances` — aggregate pending grains per address
- `credits` — per-block-credit rows with `mature_height`; this is the authoritative maturity ledger
- `payout_runs` — prepared/broadcast/confirmed/uncertain payout batches
- `payouts` — successful payouts
- `hashrate_history` — network/pool samples for the chart
- `meta` — small key/value state

Back up `pool.db` together with the wallet; it contains accounting, not keys.

## Payout semantics

- PPLNS window: 2 hours (`PPLNS_WINDOW_SECS`)
- Fee: 0% promo (`FEE_PERCENT = 0.0` in `pool.py`; set `1.0` for a 1% fee)
- Minimum payout: 0.01 XSL
- Check interval: hourly; `next_payout` is persisted in `meta`, so a restart
  keeps the countdown and does not trigger an immediate payout.
- Coinbase maturity: 24 blocks (~2h) **per credit**. `payout_once` selects only
  `credits` with `mature_height <= current network height`; new immature credits
  do not block older matured credits.
- If the wallet has no spendable balance at a check, the payout is skipped and
  retried next hour. `payout_eta_ts` is diagnostic only; the UI uses
  `next_payout_ts`.
- Each batch creates a `payout_runs` row (`prepared`). The selected credits get
  that run id, so they are not selected again. After a successful broadcast the
  run is `broadcast`; a separate confirmation thread scans blocks for the txid,
  then marks credits paid, subtracts balances and writes `payouts`.
- A `prepared` run left by a crash is marked `uncertain` at startup and is never
  auto-retried; this avoids double-pay. A broadcast tx that is not in any block
  or the mempool after `XSL_PAYOUT_CONFIRM_BLOCKS` blocks is marked `uncertain`;
  its credits stay reserved and are not auto-retried. Check the wallet and
  reconcile manually before releasing them.
- Legacy balances are migrated to the latest credited block at startup, so they
  cannot be paid before that block matures.

## Notes

- The pool is sized for a few hundred miners on a 4 vCPU / 4 GB host.
- Keep the HTTP port on localhost and put nginx/TLS in front, or use the built-in TLS listener.
- To bind TLS on port 80/443 as the unprivileged pool user, grant
  `CAP_NET_BIND_SERVICE` (see `pool/systemd/`).
- Every share's header `target_bits` must equal the cached template target; the
  pool rejects mismatches. Do not compute work from the miner-supplied header.
- The JSON-RPC pass-through is whitelisted to `get_block_template`,
  `submit_block` and `info`; `/admin` requires `XSL_ADMIN_TOKEN` and is never
  proxied by the public site.
- The pool wallet is hot. Treat the host as a wallet host.
