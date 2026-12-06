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

- Use the built-in TLS listener (`XSL_TLS_CERT`, `XSL_TLS_KEY`, `XSL_TLS_PORT`) or nginx TLS; do not expose plain 8080 to the internet.
- Keep plain HTTP on `127.0.0.1` (`XSL_LISTEN_HOST=127.0.0.1`) if nginx is in front; only bind TLS publicly.
- Run the pool as a dedicated unprivileged user (the example unit uses `xsl`).
- Disable SSH root login and use a key-only admin user with sudo.
- Enable a host firewall (only SSH, TLS/miner port, and the node P2P port) and fail2ban for sshd.
- Make the wallet, passphrase file and node cookie readable only by that user.
- Back up the pool wallet and its passphrase offline; losing either loses funds.
- Keep the node RPC on localhost and never publish its cookie.
- The pool HTTP endpoint exposes only `get_block_template`, `submit_block` and
  `info`; do not add a generic pass-through to the node RPC.
- `/admin` requires `XSL_ADMIN_TOKEN` plus an `X-Admin-Token` header; if the token is unset it returns 404. Never proxy `/admin` through the public site.
- Payout addresses must follow the node's parser: legacy mainnet `xsl1:`/`xsl2:` with 64 hex characters, or Bech32m `xsl1...` with version 1/2, a valid checksum and exactly 32 decoded bytes. Reject testnet/devnet and checksum-only strings that the node would reject.
- `payout_once` must limit selected credits to the global `spendable - reserve` budget across all addresses, oldest credits first. A per-address budget can select several groups whose sum exceeds the balance and make the whole batch skip.
- Set a firewall; only expose the miner port, 80/443 if used, SSH and the node
  P2P port if required.
- Run the pool as a dedicated unprivileged user with a systemd sandbox
  (`NoNewPrivileges`, `ProtectSystem`, `ReadWritePaths`) if possible.
- Do not commit `.env`, `pool.db`, wallets or `data/.cookie`.
- Review `pool.py` before trusting it with funds; it is deliberately small,
  but it is still software written for this deployment.
- Every submitted header's `target_bits` must equal the cached pool template's
  target. The verifier must never derive the share target from the miner's own
  header; otherwise a miner can submit an easy-target fake share.
- Payouts are hourly and require 24 confirmations; plan liquidity accordingly.
- Payout batches use `payout_runs` and only mark credits paid after the txid is
  seen in a block. A `prepared` run left by a crash is `uncertain` and is not
  auto-retried; check the wallet manually.
- The legacy plain HTTP port is a compatibility fallback only; migrate miners to
  `https://` and close it when possible.

## Miner builds

Windows binaries in releases may include GCC runtime DLLs
(`libstdc++-6.dll`, `libgcc_s_seh-1.dll`). Those are distributed under the
GCC Runtime Library Exception; see `THIRD_PARTY_NOTICES.md`. Build from source
if you do not trust a binary.
