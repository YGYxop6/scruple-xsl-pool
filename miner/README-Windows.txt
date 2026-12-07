Scruple (XSL) pool miner — Windows x86_64
==========================================

Build: Scruple v0.0.4 + pool share patch + TLS RPC + LTO optimized (generic x86-64)
Files: scruple.exe, libstdc++-6.dll, libgcc_s_seh-1.dll, data\.cookie, start-pool-miner.bat

Easiest run (auto-detects CPU topology and enables full-memory):
  Double-click start-pool-miner.bat
  It asks for your xsl1... payout address.

Manual run from THIS folder (PowerShell or CMD):

  .\scruple.exe mine --network mainnet --data-dir data --rpc https://pool.argonpool.com:80 --to <YOUR_XSL_ADDRESS> --threads 8 --full-mem --continuous

Replace <YOUR_XSL_ADDRESS> with your own xsl1... payout address.

- Threads auto: the launcher uses ALL logical processors by default, which is
  ~20-30% faster than physical cores only on SMT chips. Pass a second argument
  to override, e.g.  start-pool-miner.bat xsl1:... 12
- --full-mem needs about 2 GB free RAM. If low on RAM, omit it (slower).
- Always use --data-dir data; the miner requires data\.cookie.
- Do NOT use --wallet; it rotates the payout address after every block and splits your account.
- Keep scruple.exe, BOTH DLLs, start-pool-miner.bat and data\.cookie in the same folder. data\.cookie is a dummy token; the public pool ignores it, but the miner requires the file.
- If SmartScreen warns, choose "More info" -> "Run anyway"; this is the same source as the official GitHub repo with the pool patch.

Pool: 1% fee, PPLNS 2h window, hourly payout check, 24-block maturity (~2h). Immature balances are skipped and retried next hour.

Source: https://github.com/scruple-money/scruple
Pool patches / build scripts: https://github.com/YGYxop6/scruple-xsl-pool
Official Windows app: solo mining only; it does not understand the pool share target.
