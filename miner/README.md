# Pool-patched Scruple miner

> **Current packages (v0.1.1, 2026-12-23):** the distributed Linux/Windows miner
> packages are the **official Scruple v0.1.1 binaries** (native
> `--pool wss://pool.argonpool.com/ws` support, TLS, auto-reconnect) — no patches
> needed. See `README-Linux.txt` / `README-Windows.txt`. The patch workflow
> below is legacy material for the old v0.0.2–v0.0.5 share-target builds.

The stock Scruple miner mines at consensus difficulty. A pool needs miners to
submit shares at a much easier target, and the pool needs to know the miner's
payout address. This directory contains the small patches and reproducible
build scripts for that pool-aware miner.

Patches apply to the official **Scruple v0.0.2** source:

- https://github.com/scruple-money/scruple

## Patches

| Patch | Purpose |
|---|---|
| `patches/0001-pool-share-target.patch` | Adds `share_target_hex` support to the RandomX miner loop and sends the fixed `--to` address in `submit_block`; treats the pool's `{block:false}` response as an accepted share |
| `patches/0002-xsl-verify.patch` | Adds the `xsl-verify` helper binary used by the pool server to verify shares/blocks |
| `patches/0003-tls-rpc.patch` | Adds rustls HTTPS support to the JSON-RPC client; use `--rpc https://...` for a TLS pool |

The patches are MIT, matching upstream Scruple. See `THIRD_PARTY_NOTICES.md`.

## Linux build

```bash
./build-linux.sh
```

This clones the official repo, applies the three patches, builds `scruple` and
`xsl-verify`, and leaves a miner tarball in `dist/`.

Requirements: Rust toolchain, a C/C++ compiler, CMake. The TLS patch pulls
`rustls`, `ring`, and `webpki-roots` from crates.io.

## Windows build

On a Linux build host:

```bash
sudo apt install mingw-w64 zip
rustup target add x86_64-pc-windows-gnu
./build-windows.sh
```

The script also patches the `randomx-rs` crate for MinGW:

- removes the `randomx-benchmark` target (its `benchmark.cpp` misses `<thread>`)
- makes the build script link `stdc++` and `advapi32` for Windows GNU

The output ZIP contains:

- `scruple.exe`
- `libstdc++-6.dll`
- `libgcc_s_seh-1.dll`
- `data/.cookie` (dummy; the pool ignores it but the miner requires a cookie file)
- `README.txt`

Keep those files together. The EXE is unsigned; SmartScreen may warn.

## Run

```bash
./scruple mine --network mainnet \
  --rpc https://pool.example.com \
  --to <YOUR_XSL_ADDRESS> \
  --threads 8 --full-mem --continuous
```

- `--threads` = physical CPU core count.
- `--full-mem` needs about 2 GB RAM; omit if low.
- Use a fixed `--to`; never `--wallet` for pool mining (it rotates the payout address and splits your account).
- `data/.cookie` must exist; a dummy 64-zero file is fine for the public pool.
- Use `https://` for the TLS listener. Plain `http://` remains available only for
  old clients; do not expose it publicly if you can avoid it.

## Verified

A Windows x86_64 build of the same patches was tested on an 8-thread Ryzen 7
5800H at about 1.05-1.10 kH/s and logged `[miner] share accepted`.

TLS client builds were verified against the Let's Encrypt listener:

- Linux: `scruple mine --rpc https://pool.argonpool.com:80 ...` connects, gets a template, hashes
- Windows: the packaged EXE does the same with `data\\.cookie` present

The pool's public TLS endpoint uses port 80 because the host provider filters
443/8443; use the port printed by the pool operator.
