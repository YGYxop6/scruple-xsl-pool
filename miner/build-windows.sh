#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VERSION="${SCRUPLE_VERSION:-v0.0.4}"
WORK="${WORK_DIR:-$ROOT/.build-windows}"
DIST="${DIST_DIR:-$ROOT/dist/windows}"
SRC="$WORK/scruple"
TARGET="x86_64-pc-windows-gnu"

command -v x86_64-w64-mingw32-gcc >/dev/null || {
  echo "install mingw-w64 first: sudo apt install mingw-w64 zip" >&2; exit 1;
}
rustup target list --installed | grep -qx "$TARGET" || rustup target add "$TARGET"

rm -rf "$WORK" "$DIST"
mkdir -p "$WORK" "$DIST/data"

git clone --depth 1 --branch "$VERSION" https://github.com/scruple-money/scruple.git "$SRC"
cd "$SRC"
git apply "$ROOT/patches/0001-pool-share-target.patch" \
          "$ROOT/patches/0002-xsl-verify.patch" \
          "$ROOT/patches/0003-tls-rpc.patch" || {
  for p in "$ROOT"/patches/*.patch; do
    patch -p1 --batch --forward < "$p"
  done
}

# Fetch crates first so the randomx-rs source exists in the cargo registry.
cargo fetch

python3 - "$HOME" <<'PY'
import glob, os, sys
home = sys.argv[1]
roots = glob.glob(os.path.join(home, '.cargo/registry/src/index.crates.io-*', 'randomx-rs-1.6.0'))
if not roots:
    raise SystemExit('randomx-rs-1.6.0 source not found; run cargo fetch first')
root = roots[0]

cm = os.path.join(root, 'RandomX', 'CMakeLists.txt')
s = open(cm).read()
start = s.find('add_executable(randomx-benchmark')
marker = 'set_property(TARGET randomx-benchmark PROPERTY CXX_STANDARD 11)'
end = s.find(marker)
if start != -1 and end != -1:
    end += len(marker)
    s = s[:start] + '# randomx-benchmark disabled for MinGW cross-compilation\n' + s[end:]
    open(cm, 'w').write(s)

br = os.path.join(root, 'build.rs')
s = open(br).read()
old = '''    let target_os = env::var("CARGO_CFG_TARGET_OS").unwrap_or("linux".to_string());
    let dylib_name = match target_os.as_str() {
        "freebsd" | "macos" | "ios" => "c++",
        "windows" => "msvcrt",
        _ => "stdc++",
    };'''
new = '''    let target_os = env::var("CARGO_CFG_TARGET_OS").unwrap_or("linux".to_string());
    let target_env = env::var("CARGO_CFG_TARGET_ENV").unwrap_or_default();
    let dylib_name = match target_os.as_str() {
        "freebsd" | "macos" | "ios" => "c++",
        "windows" if target_env == "gnu" => "stdc++",
        "windows" => "msvcrt",
        _ => "stdc++",
    };'''
if old in s:
    s = s.replace(old, new, 1)
s = s.replace('if cfg!(target_os = "windows") {\n        println!("cargo:rustc-link-lib=advapi32");\n    }',
              'if target_os == "windows" {\n        println!("cargo:rustc-link-lib=advapi32");\n    }')
open(br, 'w').write(s)
print('patched randomx-rs at', root)
PY

export CC_x86_64_pc_windows_gnu=x86_64-w64-mingw32-gcc
export CXX_x86_64_pc_windows_gnu=x86_64-w64-mingw32-g++
export AR_x86_64_pc_windows_gnu=x86_64-w64-mingw32-ar
export CMAKE_SYSTEM_NAME=Windows
export CMAKE_C_COMPILER=x86_64-w64-mingw32-gcc
export CMAKE_CXX_COMPILER=x86_64-w64-mingw32-g++
export RUSTFLAGS="-C link-arg=-lstdc++ -C link-arg=-ladvapi32"

cargo build --release --target "$TARGET" --bin scruple --bin xsl-verify

cp "target/$TARGET/release/scruple.exe" "$DIST/scruple.exe"
cp "target/$TARGET/release/xsl-verify.exe" "$DIST/xsl-verify.exe"
cp "$ROOT/README-Windows.txt" "$DIST/README.txt"
printf '%064d' 0 > "$DIST/data/.cookie"

GXX_DIR="$(dirname "$(x86_64-w64-mingw32-g++ -print-file-name=libstdc++-6.dll)")"
cp "$GXX_DIR/libstdc++-6.dll" "$DIST/"
cp "$GXX_DIR/libgcc_s_seh-1.dll" "$DIST/"

cd "$DIST"
zip -qr "$ROOT/dist/scruple-pool-miner-windows-x86_64.zip" .
echo "windows package: $ROOT/dist/scruple-pool-miner-windows-x86_64.zip"
