Scruple (XSL) pool miner — Windows x86_64
==========================================

Build: Scruple v0.0.2 + pool share patch (share_target_hex + submit address)
Files: scruple.exe, libstdc++-6.dll, libgcc_s_seh-1.dll, data\.cookie

Run from THIS folder (PowerShell or CMD):

  .\scruple.exe mine --network mainnet --data-dir data --rpc https://pool.argonpool.com:80 --to <YOUR_XSL_ADDRESS> --threads 8 --full-mem --continuous

Replace <YOUR_XSL_ADDRESS> with your own xsl1... payout address.

- --threads = your physical CPU core count (Ryzen 7 5800H: 8).
- --full-mem needs about 2 GB free RAM. If low on RAM, omit it.
- Do NOT use --wallet; it rotates the payout address after every block and splits your account.
- Keep scruple.exe, BOTH DLLs and data\.cookie in the same folder. data\.cookie is a dummy token; the public pool ignores it, but the miner requires the file.
- If SmartScreen warns, choose "More info" -> "Run anyway"; this is the same source as the official GitHub repo with the pool patch.

Pool: 1% fee, PPLNS 6h, hourly payout check, 24-block maturity (~2h). Immature balances are skipped and retried next hour.

Source: https://github.com/scruple-money/scruple
Official Windows app: solo mining only; it does not understand the pool share target.
