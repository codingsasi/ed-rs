#!/bin/sh
# Rule-based baseline: transpile GNU ed 1.22 with C2Rust and build it.
# Runs inside the ed-rs-c2rust image (docker/Dockerfile, target c2rust).
# Output: baseline/c2rust/ (generated crate) and target/release/ed.
set -eu
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
if [ ! -f /.dockerenv ] && [ "${IN_DOCKER:-}" != 1 ]; then
  exec docker run --rm --network none -e IN_DOCKER=1 -u "$(id -u):$(id -g)" \
    -e HOME=/tmp -e CARGO_HOME=/opt/cargo \
    -v "$ROOT":/work:z -w /work ed-rs-c2rust sh baseline/c2rust/build.sh
fi
cd "$ROOT"
OUT=baseline/c2rust
WORK=$(mktemp -d)
cp -r third_party/ed-1.22/. "$WORK"/
( cd "$WORK" && ./configure CC=clang-19 >/dev/null && bear -- make -s >/dev/null 2>&1 )
rm -rf "$OUT/src" "$OUT/Cargo.toml" "$OUT/build.rs" "$OUT/lib.rs" "$OUT/rust-toolchain.toml" "$OUT/target"
c2rust transpile --binary main --emit-build-files --overwrite-existing \
  -o "$WORK/c2rust-out" "$WORK/compile_commands.json" > "$OUT/transpile.log" 2>&1
cp -r "$WORK"/c2rust-out/. "$OUT"/
cd "$OUT"
# The generated crate names its binary "main"; build it and expose it as "ed".
cp /opt/c2rust-prefetch.lock Cargo.lock
cargo build --release --offline > build.log 2>&1 || { tail -30 build.log; exit 1; }
cp target/release/main target/release/ed
echo "built $OUT/target/release/ed"
