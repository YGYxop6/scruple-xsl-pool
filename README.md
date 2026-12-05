# Argonpool XSL pool

Self-hosted **Scruple (XSL)** PPLNS mining pool, pool-patched miner builds for Linux and Windows, and the XSL pool frontend.

> This is unofficial community software. It is not affiliated with or endorsed by the Scruple project.
> Scruple itself is open source under the MIT license: https://github.com/scruple-money/scruple

Live deployment: https://argonpool.com/xsl/

## What is in this repo

| Path | What it is |
|---|---|
| `pool/` | Single-file Python pool server (`pool.py`), SQLite accounting, PPLNS, hourly payouts, hashrate history API |
| `miner/` | Patches and build scripts for the pool-aware Scruple miner (Linux + Windows) |
| `site/` | Static XSL pool frontend (Chinese/English, live charts, address lookup) |
| `docs/` | Architecture, deployment and API notes |

## Pool features

- 1% fee by default, PPLNS with a 6-hour window
- Share target is network difficulty x256, so CPU miners submit shares regularly
- Pool validates every share with the RandomX verifier (`xsl-verify`)
- Finds real blocks against the pool's own Scruple full node and credits 99% to PPLNS
- Hourly payout check, minimum 0.01 XSL
- Per-credit 24-block coinbase maturity (~2 hours). The payout thread only pays credits whose `mature_height` is reached; immature credits wait for a later hourly check, and older matured credits are not blocked by newer immature ones
- SQLite accounting, no external database; the next payout time is persisted and a restart does not trigger an immediate payout
- Network + pool hashrate history (`/api/history`), chart frontend included
- Chinese and English UI, address lookup

## Miner quick start

### Linux x86_64

```bash
chmod +x scruple
./scruple mine --network mainnet \
  --rpc http://pool.example.com:8080 \
  --to <YOUR_XSL_ADDRESS> \
  --threads 8 --full-mem --continuous
```

### Windows x86_64

Use the packaged Windows ZIP from the site (or build it with `miner/build-windows.sh`).
Keep `scruple.exe`, both DLLs and `data\.cookie` in the same folder, then:

```powershell
.\scruple.exe mine --network mainnet --rpc http://pool.example.com:8080 --to <YOUR_XSL_ADDRESS> --threads 8 --full-mem --continuous
```

`data/.cookie` is a dummy file; the public pool ignores it, but the miner requires it.
`--threads` should be your physical core count. `--full-mem` needs about 2 GB of RAM.
Never use `--wallet` for pool mining; use a fixed `--to`.

## Pool operator quick start

```bash
git clone https://github.com/YGYxop6/scruple-xsl-pool.git
cd scruple-xsl-pool
cp pool/config.example.env /etc/xsl-pool.env
# edit /etc/xsl-pool.env: pool address, wallet path, node paths
sudo -u xsl set -a; . /etc/xsl-pool.env; set +a
python3 pool/pool.py
```

See `docs/DEPLOY.md` for the full node + pool + nginx setup.

## Security

This software controls a hot pool wallet. Read `SECURITY.md` before deploying.
Never commit a wallet, seed phrase, passphrase, node cookie, API key or `.env` file.

## License

MIT for the pool server, miner patches/build scripts and frontend, unless a file says otherwise.
Scruple, RandomX and GCC runtime components have their own licenses; see `THIRD_PARTY_NOTICES.md`.
