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

if [ -n "${MCMPY_BOARD_PROFILE:-}" ]; then
    PROFILE_PATH="$MCMPY_BOARD_PROFILE"
    case "$PROFILE_PATH" in
        /*) ;;
        *) PROFILE_PATH="$ROOT/$PROFILE_PATH" ;;
    esac
    BOARD_MODULE="$BUILD_DIR/_mcmpy_board.py"
    python3 - "$PROFILE_PATH" "$BOARD_MODULE" <<'PY'
import json
import sys

with open(sys.argv[1], "r") as f:
    profile = json.load(f)
with open(sys.argv[2], "w") as f:
    f.write("# Auto-generated from boards/%s.json; do not edit.\n" % profile["id"])
    f.write("PROFILE = %r\n" % (profile,))
PY
    export MCMPY_BOARD_PROFILE_MODULE="$BOARD_MODULE"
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
