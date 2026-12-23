# Argonpool XSL pool

Self-hosted **Scruple (XSL)** PPLNS mining pool, packaged official miner downloads for Linux and Windows, and the XSL pool frontend.

> This is unofficial community software. It is not affiliated with or endorsed by the Scruple project.
> Scruple itself is open source under the MIT license: https://github.com/scruple-money/scruple

Live deployment: https://argonpool.com/xsl/

## Quick start

XSL is RandomX — CPU only. Mine straight to this pool:

**Linux**

```bash
mkdir xsl-miner && cd xsl-miner
curl -fsSLo miner.tar.gz https://argonpool.com/xsl/miner
tar -xzf miner.tar.gz
chmod +x scruple start-pool-miner.sh
./start-pool-miner.sh <YOUR_XSL_ADDRESS>
```

**Windows** — download <https://argonpool.com/xsl/miner-windows>, unzip, put your address into `start-pool-miner.bat`, run it.

Prebuilt binaries are also attached to [Releases](https://github.com/YGYxop6/scruple-xsl-pool/releases). Pool endpoint: `wss://pool.argonpool.com/ws` (legacy TLS RPC `https://pool.argonpool.com:80` is still accepted). Always pass `--to <address>`, never `--wallet`.

## What is in this repo

| Path | What it is |
|---|---|
| `pool/` | Single-file Python pool server (`pool.py`), SQLite accounting, PPLNS, payout runs + confirmation, hashrate history API |
| `miner/` | Miner package READMEs (official Scruple v0.1.1 builds) and legacy patch/build scripts |
| `site/` | Static XSL pool frontend (Chinese/English, live charts, address lookup) |
| `docs/` | Architecture, deployment and API notes |

## Pool features

- 0% fee promo (`FEE_PERCENT` in `pool.py`; set `1.0` for the 1% fee default), PPLNS with a 2-hour window
- Share target is network difficulty x16,384 (`SHARE_MULTIPLIER`), so CPU miners submit shares regularly
- Pool validates every share with the RandomX verifier (`xsl-verify`; `XSL_VERIFY_WORKERS` concurrent processes)
- Finds real blocks against the pool's own Scruple full node and credits the distributable reward (100% at 0% fee) to PPLNS
- Hourly payout check, minimum 0.01 XSL
- Per-credit 24-block coinbase maturity (~2 hours). The payout thread only pays credits whose `mature_height` is reached; immature credits wait for a later hourly check, and older matured credits are not blocked by newer immature ones
- SQLite accounting, no external database; the next payout time is persisted and a restart does not trigger an immediate payout
- Payout runs are recorded and only marked paid after the txid is seen in a block; a crash or an unconfirmed tx cannot silently double-pay
- Payouts are split into batches (`XSL_PAYOUT_MAX_ADDRESSES`, default 100 addresses per transaction)
- Optional TLS listener (Python `ssl`) with a Let's Encrypt or custom certificate; the miner supports `https://` via rustls
- Network + pool hashrate history (`/api/history`), chart frontend included
- Chinese and English UI, address lookup

## Miner quick start

### Linux x86_64

```bash
chmod +x scruple
./scruple mine --network mainnet \
  --pool wss://pool.example.com/ws \
  --worker myrig \
  --to <YOUR_XSL_ADDRESS> \
  --threads 8 --full-mem --continuous
```

`--pool` needs no `--data-dir` or cookie file; the miner reconnects automatically.

### Windows x86_64

Use the packaged Windows ZIP from the site (official Scruple v0.1.1 MSVC build: a single `scruple.exe`, no DLLs or data folder needed):

```powershell
.\scruple.exe mine --network mainnet --pool wss://pool.example.com/ws --worker myrig --to <YOUR_XSL_ADDRESS> --threads 8 --full-mem --continuous
```

`--threads` defaults to all logical CPUs (physical cores on laptops). `--full-mem` needs about 2 GB of RAM.
`--idle` (v0.1.0+) mines only with spare CPU. Never use `--wallet` for pool mining; use a fixed `--to`.

## Pool operator quick start

```bash
git clone https://github.com/YGYxop6/scruple-xsl-pool.git
cd scruple-xsl-pool
useradd --system --home /opt/xsl-pool --shell /usr/sbin/nologin xsl
cp pool/config.example.env /etc/xsl-pool.env
chmod 600 /etc/xsl-pool.env
# edit paths, XSL_POOL_ADDRESS, TLS cert/key
sudo -u xsl env $(grep -v '^#' /etc/xsl-pool.env | xargs) python3 /opt/xsl-pool/pool.py
```

See `docs/DEPLOY.md` for the full node + pool + nginx setup.

## Security

This software controls a hot pool wallet. Read `SECURITY.md` before deploying.
Never commit a wallet, seed phrase, passphrase, node cookie, API key or `.env` file.

## License

MIT for the pool server, miner patches/build scripts and frontend, unless a file says otherwise.
Scruple, RandomX and GCC runtime components have their own licenses; see `THIRD_PARTY_NOTICES.md`.
