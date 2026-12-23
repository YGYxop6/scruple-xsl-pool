Scruple (XSL) pool miner — argonpool.com   v0.1.1
==================================================

Binary:  official Scruple v0.1.1, x86_64 Linux, glibc >= 2.34 (Ubuntu 22.04+/Debian 12+)
sha256:  b04aedb4b2e1999fc92e6027a4e5c71e37ca36a8ee83e6c107450efcad42650c

Contents
  scruple                 miner (native pool WebSocket client, TLS, auto-reconnect)
  start-pool-miner.sh     launcher (auto threads, full-mem, huge-page hint)
  README.txt              this file

Quick start
  chmod +x scruple start-pool-miner.sh
  ./start-pool-miner.sh <xsl1:...> [threads] [worker]

Or run the binary directly:
  ./scruple mine --network mainnet --pool wss://pool.argonpool.com/ws \
    --worker myrig --to <xsl1:...> --threads 8 --full-mem

Arguments
  <xsl1:...>   your payout address (required; never use --wallet, it rotates addresses)
  threads      optional; default = physical cores on laptops, logical CPUs on desktops/servers
  worker       optional worker name shown on the pool dashboard (default: hostname)

Pool
  URL      wss://pool.argonpool.com/ws   (TLS; no data-dir or cookie file needed)
  Web      https://argonpool.com/xsl/miner
  Mode     PPLNS 2h window, 1% fee, hourly payout check, 24-block maturity
  Reconnect handled by the miner (2s -> exponential backoff, dataset kept in RAM)

Notes
  --full-mem needs ~2 GB free RAM; omit it on small machines (slower but works).
  Linux huge pages (optional, ~20-40% faster): sudo sysctl -w vm.nr_hugepages=1536
  --idle (new in v0.1.0): mine only with spare CPU — workers scale down as other apps
  or CPU temperature rise (tune with --idle-max-load / --idle-max-temp).
  Ctrl-C stops cleanly. The miner reconnects automatically after network or pool restarts.
  Old guides mentioning --rpc https://pool.argonpool.com:80 still work, but wss:// pool mode
  is the supported path in v0.1.1 (proper share protocol, template validation, auto-reconnect).

Source: https://github.com/scruple-money/scruple (tag v0.1.1)
