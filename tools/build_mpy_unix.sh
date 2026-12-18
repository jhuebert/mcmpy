#!/usr/bin/env bash
# Build a MicroPython unix-port binary with the _mcmpy module and frozen SDK.
# Good for local smoke tests and CI; hardware images use the same C module via
# micropython/micropython.cmake.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MPY_DIR="${MICROPYTHON_DIR:-$ROOT/build/micropython-src}"
BUILD_DIR="$ROOT/build"
mkdir -p "$BUILD_DIR"

if [ ! -d "$MPY_DIR/.git" ]; then
    echo "==> cloning MicroPython into $MPY_DIR"
    git clone --depth 1 https://github.com/micropython/micropython.git "$MPY_DIR"
    (cd "$MPY_DIR" && git submodule update --init --depth 1)
fi

VARIANT="${MPY_VARIANT:-standard}"
cd "$MPY_DIR/ports/unix"
MCMPY_SDK_DIR="$ROOT/sdk" make -j"$(nproc)" \
    VARIANT="$VARIANT" \
    USER_C_MODULES="$ROOT/micropython" \
    FROZEN_MANIFEST="$ROOT/micropython/manifest.py"

OUT="$MPY_DIR/ports/unix/build-$VARIANT/micropython"
if [ ! -f "$OUT" ]; then
    echo "expected MicroPython binary at $OUT" >&2
    exit 1
fi
cp "$OUT" "$BUILD_DIR/micropython"
echo "==> built $BUILD_DIR/micropython (variant: $VARIANT)"
