Scruple (XSL) pool miner — Linux x86_64
=======================================

Build: Scruple v0.0.2 + pool share patch (share_target_hex + submit address)
Files: scruple, data/.cookie, README.txt, start-pool-miner.sh

Run from THIS folder:

  chmod +x scruple
  ./scruple mine --network mainnet --rpc https://pool.argonpool.com:80 --to <YOUR_XSL_ADDRESS> --threads 8 --full-mem --continuous

Replace <YOUR_XSL_ADDRESS> with your own xsl1... payout address.

- --threads = all logical CPUs (`nproc`); pass a second argument to override.
- --full-mem needs about 2 GB free RAM. If low on RAM, omit it.
- Do NOT use --wallet; it rotates the payout address after every block and splits your account.
- data/.cookie is a dummy token; the public pool ignores it, but the miner requires the file. Keep it.

Pool: 1% fee, PPLNS 6h, hourly payout check, 24-block maturity (~2h). Immature balances are skipped and retried next hour.

Source: https://github.com/scruple-money/scruple
Official miner does not understand the pool share target; use this pool build.
