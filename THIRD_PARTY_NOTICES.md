# Third-party notices

This repository contains original code plus patches/build instructions for
third-party projects.

## Scruple

- Project: https://github.com/scruple-money/scruple
- License: MIT
- The miner patches in `miner/patches/` are derivative works of Scruple.
- Scruple's MIT license and copyright notice apply to those portions.

## RandomX

- Project: https://github.com/tevador/RandomX
- License: BSD-3-Clause
- RandomX is pulled in by the `randomx-rs` crate and compiled by the miner build.

## GCC runtime (Windows build)

The Windows ZIP produced by `miner/build-windows.sh` includes:

- `libstdc++-6.dll`
- `libgcc_s_seh-1.dll`

These come from the MinGW-w64 GCC toolchain and are distributed under the
GNU GPL v3 with the GCC Runtime Library Exception. If you redistribute the
ZIP, keep the runtime exception notice and make the corresponding GCC source
available as required by that license. Building from source avoids shipping
prebuilt DLLs.

## rustls / ring / webpki-roots

The TLS miner patch links:

- rustls — Apache-2.0 / MIT / ISC
- ring — ISC-style / OpenSSL-style
- webpki-roots — MPL-2.0

See the crate metadata in `Cargo.lock` for the exact versions.

## JetBrains Mono

The frontend uses JetBrains Mono via Google Fonts. JetBrains Mono is licensed
under the SIL Open Font License 1.1; the font files are not bundled in this
repository.

## Other frontend dependencies

No JavaScript framework is bundled. The pages use plain HTML/CSS/JS and the
files in `site/`.
