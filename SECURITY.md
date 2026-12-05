# Security

## Reporting

Please open a private security advisory on GitHub instead of a public issue
for vulnerabilities that could affect pool funds, miner payouts or node RPC.
Do not include wallet seeds, passphrases or production credentials in a report.

## Threat model

This repository is a **hot-wallet pool**. A deployment typically has:

- a Scruple full node with its JSON-RPC cookie on localhost
- a pool wallet file and a passphrase file
- a public HTTP endpoint that accepts miner work
- a SQLite database with shares and balances

Compromise of the host or the pool wallet is a total loss of pool funds.
Run the pool on a dedicated host, keep the wallet passphrase off the web root,
and only expose the endpoints you need.

## Hardening checklist

- Put nginx (or another TLS terminator) in front of the pool; do not expose
  port 8080 directly to the internet.
- Bind the pool to `127.0.0.1` (`XSL_LISTEN_HOST=127.0.0.1`).
- Run the pool as a dedicated unprivileged user.
- Make the wallet, passphrase file and node cookie readable only by that user.
- Back up the pool wallet and its passphrase offline; losing either loses funds.
- Keep the node RPC on localhost and never publish its cookie.
- Set a firewall; only expose 80/443 and the node P2P port if required.
- Do not commit `.env`, `pool.db`, wallets or `data/.cookie`.
- Review `pool.py` before trusting it with funds; it is deliberately small,
  but it is still software written for this deployment.
- Payouts are hourly and require 24 confirmations; plan liquidity accordingly.

## Miner builds

Windows binaries in releases may include GCC runtime DLLs
(`libstdc++-6.dll`, `libgcc_s_seh-1.dll`). Those are distributed under the
GCC Runtime Library Exception; see `THIRD_PARTY_NOTICES.md`. Build from source
if you do not trust a binary.
