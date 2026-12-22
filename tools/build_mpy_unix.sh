#!/usr/bin/env bash
# Build a MicroPython unix-port binary with the _mcmpy module and frozen SDK.
# Good for local smoke tests and CI; hardware images use the same C module via
# micropython/micropython.cmake.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MPY_DIR="${MICROPYTHON_DIR:-$ROOT/build/micropython-src}"
BUILD_DIR="$ROOT/build"
mkdir -p "$BUILD_DIR"

# shellcheck disable=SC1091
source "$ROOT/tools/_micropython.sh"
ensure_micropython "$ROOT" "$MPY_DIR"
ensure_mpy_submodules "$MPY_DIR" lib/mbedtls lib/micropython-lib lib/berkeley-db-1.xx lib/libffi lib/axtls

if [ -n "${MCMPY_BOARD_PROFILE:-}" ]; then
    PROFILE_PATH="$MCMPY_BOARD_PROFILE"
    case "$PROFILE_PATH" in
        /*) ;;
        *) PROFILE_PATH="$ROOT/$PROFILE_PATH" ;;
    esac
    BOARD_MODULE="$BUILD_DIR/_mcmpy_board.py"
    write_board_module "$PROFILE_PATH" "$BOARD_MODULE"
    export MCMPY_BOARD_PROFILE_MODULE="$BOARD_MODULE"
fi

VARIANT="${MPY_VARIANT:-standard}"
export MCMPY_BUILD_ROOT="${MCMPY_BUILD_ROOT:-$BUILD_DIR}"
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
