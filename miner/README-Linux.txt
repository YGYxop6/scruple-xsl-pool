Scruple (XSL) pool miner — Linux x86_64
=======================================

Build: Scruple v0.0.5 + pool share patch (share_target_hex + submit address)
Files: scruple, data/.cookie, README.txt, start-pool-miner.sh

Easiest run (asks for your address, uses all logical CPUs and 2 GB full-mem):

  chmod +x scruple start-pool-miner.sh
  ./start-pool-miner.sh

Or pass the address up front:  ./start-pool-miner.sh <YOUR_XSL_ADDRESS>

Manual run from THIS folder:

  ./scruple mine --network mainnet --data-dir data --rpc https://pool.argonpool.com:80 --to <YOUR_XSL_ADDRESS> --threads $(nproc) --full-mem --continuous

Speed tips, in order of impact:

1. Threads = all logical CPUs. The launcher defaults to $(nproc); on SMT chips
   that is ~20-30% faster than one thread per physical core. Override with a
   second argument:  ./start-pool-miner.sh xsl1:... 12
2. Huge pages, ~20-40% more H/s. Run once as root before mining:
     sudo sysctl -w vm.nr_hugepages=1536
   Persist it:  echo 'vm.nr_hugepages=1536' | sudo tee /etc/sysctl.d/99-xsl.conf
3. --full-mem needs about 2 GB free RAM. If low on RAM, omit it (slower).

- Do NOT use --wallet; it rotates the payout address after every block and splits your account.
- data/.cookie is a dummy token; the public pool ignores it, but the miner requires the file. Keep it.

Pool: 1% fee, PPLNS 2h window, hourly payout check, 24-block maturity (~2h). Immature balances are skipped and retried next hour.

Source: https://github.com/scruple-money/scruple
Official miner does not understand the pool share target; use this pool build.
