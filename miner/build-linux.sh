#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VERSION="${SCRUPLE_VERSION:-v0.0.4}"
WORK="${WORK_DIR:-$ROOT/.build-linux}"
DIST="${DIST_DIR:-$ROOT/dist/linux}"
SRC="$WORK/scruple"

rm -rf "$WORK" "$DIST"
mkdir -p "$WORK" "$DIST/data"

git clone --depth 1 --branch "$VERSION" https://github.com/scruple-money/scruple.git "$SRC"
cd "$SRC"
git apply "$ROOT/patches/0001-pool-share-target.patch" \
          "$ROOT/patches/0002-xsl-verify.patch" \
          "$ROOT/patches/0003-tls-rpc.patch"

cargo build --release --bin scruple --bin xsl-verify

cp target/release/scruple "$DIST/scruple"
cp target/release/xsl-verify "$DIST/xsl-verify"
cp "$ROOT/README-Linux.txt" "$DIST/README.txt"
printf '%064d' 0 > "$DIST/data/.cookie"
chmod +x "$DIST/scruple" "$DIST/xsl-verify"

cd "$DIST"
tar -czf "$ROOT/dist/scruple-pool-miner-linux-x86_64.tar.gz" .
echo "miner package: $ROOT/dist/scruple-pool-miner-linux-x86_64.tar.gz"
echo "pool verifier: $DIST/xsl-verify"
