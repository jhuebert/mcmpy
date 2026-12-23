#!/usr/bin/env bash
# Build mpy-cross for the pinned MicroPython version and print its path.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MPY_DIR="${MICROPYTHON_DIR:-$ROOT/build/micropython-src}"

# shellcheck disable=SC1091
source "$ROOT/tools/_micropython.sh"
ensure_micropython "$ROOT" "$MPY_DIR" >&2

make -C "$MPY_DIR/mpy-cross" -j"$(nproc)" >&2
cd "$MPY_DIR/mpy-cross"
printf '%s/build/mpy-cross\n' "$(pwd)"
