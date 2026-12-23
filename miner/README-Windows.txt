Scruple (XSL) pool miner — argonpool.com   v0.1.1
==================================================

Binary:  official Scruple v0.1.1, Windows x86_64 (MSVC build, no DLLs needed)
sha256:  3aed35523e4091b434fb939efaf057e0ca33e7e49b7c01d5da4f4343f7fee413

Contents
  scruple.exe             miner (native pool WebSocket client, TLS, auto-reconnect)
  start-pool-miner.bat    launcher (auto threads, full-mem, high priority)
  README.txt              this file

Quick start
  Double-click start-pool-miner.bat, or from cmd:
  start-pool-miner.bat <xsl1:...> [threads]

Or run the exe directly:
  scruple.exe mine --network mainnet --pool wss://pool.argonpool.com/ws ^
    --worker myrig --to <xsl1:...> --threads 8 --full-mem

Arguments
  <xsl1:...>   your payout address (required; never use --wallet, it rotates addresses)
  threads      optional; default = physical cores on laptops, logical CPUs on desktops

Pool
  URL      wss://pool.argonpool.com/ws   (TLS; no data folder or cookie needed)
  Web      https://argonpool.com/xsl/miner
  Mode     PPLNS 2h window, 1% fee, hourly payout check, 24-block maturity
  Reconnect handled by the miner (2s -> exponential backoff, dataset kept in RAM)

Notes
  --full-mem needs ~2 GB free RAM; omit it on small machines (slower but works).
  --idle (new in v0.1.0): mine only with spare CPU — workers scale down as other apps
  or CPU temperature rise (tune with --idle-max-load / --idle-max-temp).
  Ctrl-C stops cleanly. The miner reconnects automatically after network or pool restarts.
  Windows SmartScreen may warn because the binary is unsigned: More info -> Run anyway.
  Old guides mentioning --rpc https://pool.argonpool.com:80 still work, but wss:// pool mode
  is the supported path in v0.1.1 (proper share protocol, template validation, auto-reconnect).

Source: https://github.com/scruple-money/scruple (tag v0.1.1)