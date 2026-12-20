#!/usr/bin/env bash
# Build an mcmpy MicroPython image for a board profile.
#
#   tools/build_image.sh unix
#   tools/build_image.sh waveshare_rp2040_lora
#   tools/build_image.sh heltec_v3 --image connected
#
# Environment:
#   MICROPYTHON_DIR  existing MicroPython checkout (cloned into build/ if unset)
#   BUILD_DIR        override the per-image build directory
#   IDF_PATH         ESP-IDF checkout (source export.sh first for ESP32 builds)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MPY_DIR="${MICROPYTHON_DIR:-$ROOT/build/micropython-src}"
BOARD_ID=""
IMAGE=""
OUTPUT=""
BUILD_ROOT=""

usage() {
    sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'
}

while [ $# -gt 0 ]; do
    case "$1" in
        --image) IMAGE="$2"; shift 2 ;;
        --mpy-dir) MPY_DIR="$2"; shift 2 ;;
        --output) OUTPUT="$2"; shift 2 ;;
        --build-dir) BUILD_ROOT="$2"; shift 2 ;;
        --list)
            python3 - "$ROOT/boards" <<'PY'
import glob, json, os, sys
for path in sorted(glob.glob(os.path.join(sys.argv[1], "*.json"))):
    p = json.load(open(path))
    print("%-28s %-8s %-10s %s" % (p["id"], p["mcu"], p.get("image", "kernel"), p.get("mpy_board", "-")))
PY
            exit 0
            ;;
        -h|--help) usage; exit 0 ;;
        -*) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
        *) BOARD_ID="$1"; shift ;;
    esac
done

if [ -z "$BOARD_ID" ]; then
    usage >&2
    exit 2
fi

mkdir -p "$ROOT/dist"

if [ "$BOARD_ID" = "unix" ]; then
    MICROPYTHON_DIR="$MPY_DIR" "$ROOT/tools/build_mpy_unix.sh"
    OUT="${OUTPUT:-$ROOT/dist/mcmpy-unix}"
    cp "$ROOT/build/micropython" "$OUT"
    echo "==> image: $OUT"
    exit 0
fi

PROFILE="$ROOT/boards/$BOARD_ID.json"
if [ ! -f "$PROFILE" ]; then
    echo "unknown board profile: $BOARD_ID (try --list)" >&2
    exit 2
fi

meta() {
    python3 - "$PROFILE" "$1" <<'PY'
import json, sys
p = json.load(open(sys.argv[1]))
print(p.get(sys.argv[2], ""))
PY
}

MCU="$(meta mcu)"
IMAGE_DEFAULT="$(meta image)"
MPY_BOARD="$(meta mpy_board)"
[ -n "$IMAGE" ] || IMAGE="$IMAGE_DEFAULT"
[ -n "$IMAGE" ] || IMAGE="kernel"

if [ -z "$MPY_BOARD" ]; then
    echo "board profile $BOARD_ID has no mpy_board mapping" >&2
    exit 2
fi
BOARD_NAME="$(basename "$MPY_BOARD")"
BOARD_DIR="$ROOT/boards/micropython/$MPY_BOARD"
if [ ! -d "$BOARD_DIR" ]; then
    echo "missing MicroPython board directory: $BOARD_DIR" >&2
    exit 2
fi

if [ ! -d "$MPY_DIR/.git" ]; then
    echo "==> cloning MicroPython into $MPY_DIR"
    git clone --depth 1 https://github.com/micropython/micropython.git "$MPY_DIR"
    (cd "$MPY_DIR" && git submodule update --init --depth 1)
fi

BUILD_ROOT="${BUILD_ROOT:-$ROOT/build/image-$BOARD_ID-$IMAGE}"
mkdir -p "$BUILD_ROOT"
BUILD_ROOT="$(cd "$BUILD_ROOT" && pwd)"

# Freeze the selected board profile into the image as the _mcmpy_board module.
BOARD_MODULE="$BUILD_ROOT/_mcmpy_board.py"
python3 - "$PROFILE" "$BOARD_MODULE" <<'PY'
import json
import sys

with open(sys.argv[1], "r") as f:
    profile = json.load(f)
with open(sys.argv[2], "w") as f:
    f.write("# Auto-generated from boards/%s.json; do not edit.\n" % profile["id"])
    f.write("PROFILE = %r\n" % (profile,))
PY
export MCMPY_BOARD_PROFILE_MODULE="$BOARD_MODULE"
export MCMPY_IMAGE="$IMAGE"

export MCMPY_SDK_DIR="$ROOT/sdk"
COMMON_MAKE_ARGS=(
    -j"$(nproc)"
    BOARD="$BOARD_NAME"
    BOARD_DIR="$BOARD_DIR"
    BUILD="$BUILD_ROOT"
    USER_C_MODULES="$ROOT/micropython"
    FROZEN_MANIFEST="$ROOT/micropython/manifest.py"
)

case "$MCU" in
    rp2040|rp2350)
        if [ ! -f "$MPY_DIR/lib/pico-sdk/README.md" ] || [ ! -d "$MPY_DIR/lib/tinyusb/src" ]; then
            echo "==> initialising RP2 submodules"
            (cd "$MPY_DIR" && git submodule update --init --depth 1 lib/pico-sdk lib/tinyusb)
        fi
        if ! command -v arm-none-eabi-gcc >/dev/null 2>&1; then
            for cand in \
                "${PIO_TOOLCHAIN:-}" \
                "$HOME/.platformio/packages/toolchain-gccarmnoneeabi/bin" \
                "/opt/arm-none-eabi/bin"; do
                if [ -n "$cand" ] && [ -x "$cand/arm-none-eabi-gcc" ]; then
                    export PATH="$cand:$PATH"
                    break
                fi
            done
        fi
        if ! command -v arm-none-eabi-gcc >/dev/null 2>&1; then
            echo "arm-none-eabi-gcc not found; install the Arm toolchain or set PATH" >&2
            exit 1
        fi
        echo "==> building $BOARD_ID ($IMAGE) for $MCU with MicroPython $MPY_DIR"
        make -C "$MPY_DIR/ports/rp2" "${COMMON_MAKE_ARGS[@]}"
        ARTIFACT="$BUILD_ROOT/firmware.uf2"
        EXT="uf2"
        ;;
    esp32*)
        if ! command -v idf.py >/dev/null 2>&1; then
            if [ -n "${IDF_PATH:-}" ] && [ -f "$IDF_PATH/export.sh" ]; then
                # shellcheck disable=SC1090
                source "$IDF_PATH/export.sh" >/dev/null
            fi
        fi
        if ! command -v idf.py >/dev/null 2>&1; then
            echo "ESP-IDF (idf.py) not found. Install ESP-IDF and run '. \$IDF_PATH/export.sh' first." >&2
            exit 1
        fi
        echo "==> building $BOARD_ID ($IMAGE) for $MCU with MicroPython $MPY_DIR"
        make -C "$MPY_DIR/ports/esp32" "${COMMON_MAKE_ARGS[@]}"
        ARTIFACT=""
        for cand in "$BUILD_ROOT/firmware.bin" "$BUILD_ROOT/micropython.bin" "$BUILD_ROOT/firmware.uf2"; do
            if [ -f "$cand" ]; then
                ARTIFACT="$cand"
                break
            fi
        done
        if [ -z "$ARTIFACT" ]; then
            echo "build finished but no firmware.bin/.uf2 found in $BUILD_ROOT" >&2
            exit 1
        fi
        EXT="${ARTIFACT##*.}"
        ;;
    *)
        echo "unsupported MCU $MCU for board $BOARD_ID" >&2
        exit 2
        ;;
esac

OUT="${OUTPUT:-$ROOT/dist/mcmpy-$BOARD_ID-$IMAGE.$EXT}"
cp "$ARTIFACT" "$OUT"
echo "==> image: $OUT ($(stat -c%s "$OUT" 2>/dev/null || wc -c < "$OUT") bytes)"
