#!/usr/bin/env bash
# Build/find a firmware image, flash it, and copy /main.py to the device.
#
#   tools/deploy.sh heltec_v3 --main main.py --port /dev/ttyUSB0
#   tools/deploy.sh waveshare_rp2040_lora --main main.py
#   tools/deploy.sh xiao_s3_wio --firmware mcmpy-xiao_s3_wio-connected.bin --port /dev/ttyACM0
#   tools/deploy.sh t1000e --main apps/repeater/main.py --port /dev/ttyACM0
#   tools/deploy.sh xiao_s3_wio --port /dev/ttyACM0   # flash only; then manager mode
#
# Uses a prebuilt dist/mcmpy-<board>-<image>.<ext> when present; otherwise (or
# with --build) runs tools/build_image.sh.  --firmware FILE flashes a specific
# release artifact and (without --main) updates firmware only, preserving
# /main.py and /config.  Board profiles are embedded in the image by the build
# script, so no /boards copy is required.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

usage() {
    sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'
}

BOARD_ID=""
PORT="${ESPPORT:-}"
MAIN=""
FIRMWARE=""
declare -a EXTRA_FILES=()
IMAGE=""
BUILD=0
ERASE=0
NO_FLASH=0
DRY_RUN=0

while [ $# -gt 0 ]; do
    case "$1" in
        --main) MAIN="$2"; shift 2 ;;
        --firmware) FIRMWARE="$2"; shift 2 ;;
        --file) EXTRA_FILES+=("$2"); shift 2 ;;
        --port) PORT="$2"; shift 2 ;;
        --image) IMAGE="$2"; shift 2 ;;
        --build) BUILD=1; shift ;;
        --erase) ERASE=1; shift ;;
        --no-flash) NO_FLASH=1; shift ;;
        --dry-run) DRY_RUN=1; shift ;;
        -h|--help) usage; exit 0 ;;
        -*) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
        *)
            if [ -n "$BOARD_ID" ]; then
                echo "unexpected argument: $1" >&2
                exit 2
            fi
            BOARD_ID="$1"
            shift
            ;;
    esac
done

if [ -z "$BOARD_ID" ]; then
    usage >&2
    exit 2
fi

PROFILE="$ROOT/boards/$BOARD_ID.json"
if [ ! -f "$PROFILE" ]; then
    echo "unknown board profile: $BOARD_ID (try tools/build_image.sh --list)" >&2
    exit 2
fi

meta() {
    python3 - "$PROFILE" "$1" <<'PY'
import json
import sys

with open(sys.argv[1], "r") as f:
    print(json.load(f).get(sys.argv[2], ""))
PY
}

MCU="$(meta mcu)"
if [ -z "$IMAGE" ]; then
    IMAGE="$(meta image)"
fi
[ -n "$IMAGE" ] || IMAGE="kernel"

case "$MCU" in
    rp2040|rp2350|nrf52840) EXT="uf2" ;;
    esp32*) EXT="bin" ;;
    *) echo "unsupported MCU $MCU for board $BOARD_ID" >&2; exit 2 ;;
esac

ARTIFACT="$ROOT/dist/mcmpy-$BOARD_ID-$IMAGE.$EXT"
if [ -n "$FIRMWARE" ]; then
    ARTIFACT="$FIRMWARE"
    if [ ! -f "$ARTIFACT" ] && [ "$DRY_RUN" = 0 ]; then
        echo "firmware file not found: $FIRMWARE" >&2
        exit 1
    fi
fi

run() {
    if [ "$DRY_RUN" = 1 ]; then
        printf '+'
        for arg in "$@"; do
            printf ' %q' "$arg"
        done
        printf '\n'
        return 0
    fi
    "$@"
}

if [ -z "$FIRMWARE" ] && { [ "$BUILD" = 1 ] || [ ! -f "$ARTIFACT" ]; }; then
    if [ "$DRY_RUN" = 1 ]; then
        echo "[dry-run] would build firmware image: $ARTIFACT"
    else
        echo "==> building $BOARD_ID ($IMAGE) image"
        "$ROOT/tools/build_image.sh" "$BOARD_ID" --image "$IMAGE"
    fi
fi

if [ "$NO_FLASH" = 0 ]; then
    case "$MCU" in
        rp2040|rp2350)
            MOUNT=""
            for cand in \
                "/media/$USER/RPI-RP2" \
                "/run/media/$USER/RPI-RP2" \
                "$HOME/media/RPI-RP2" \
                "/Volumes/RPI-RP2" \
                "/mnt/RPI-RP2"; do
                if [ -d "$cand" ]; then
                    MOUNT="$cand"
                    break
                fi
            done
            if [ "$DRY_RUN" = 1 ]; then
                echo "[dry-run] RP2040: hold BOOTSEL and copy $ARTIFACT to RPI-RP2/"
                run cp "$ARTIFACT" "${MOUNT:-/media/$USER/RPI-RP2}/"
            else
                if [ -z "$MOUNT" ]; then
                    echo "RPI-RP2 drive not found." >&2
                    echo "Hold BOOTSEL while plugging in the board, then rerun." >&2
                    exit 1
                fi
                echo "==> flashing $BOARD_ID via $MOUNT"
                cp "$ARTIFACT" "$MOUNT/"
                sync 2>/dev/null || true
                sleep 2
            fi
            ;;
        nrf52840)
            MOUNT=""
            for cand in \
                "/media/$USER/T1000-E" \
                "/run/media/$USER/T1000-E" \
                "$HOME/media/T1000-E" \
                "/Volumes/T1000-E" \
                "/mnt/T1000-E"; do
                if [ -d "$cand" ]; then
                    MOUNT="$cand"
                    break
                fi
            done
            if [ "$DRY_RUN" = 1 ]; then
                echo "[dry-run] T1000-E UF2: enter the UF2 bootloader, copy .uf2 to T1000-E/"
                run cp "$ARTIFACT" "${MOUNT:-/media/$USER/T1000-E}/"
            else
                if [ -z "$MOUNT" ]; then
                    echo "T1000-E UF2 drive not found." >&2
                    echo "Enter the UF2 bootloader (drive labelled T1000-E), then rerun." >&2
                    exit 1
                fi
                echo "==> flashing $BOARD_ID via $MOUNT"
                cp "$ARTIFACT" "$MOUNT/"
                sync 2>/dev/null || true
                sleep 2
            fi
            ;;
        esp32*)
            if [ -z "$PORT" ]; then
                for cand in /dev/ttyUSB* /dev/ttyACM*; do
                    if [ -e "$cand" ]; then
                        PORT="$cand"
                        break
                    fi
                done
            fi
            if [ -z "$PORT" ] && [ "$DRY_RUN" = 0 ]; then
                echo "serial port not found; pass --port /dev/ttyUSB0" >&2
                exit 1
            fi
            PORT="${PORT:-/dev/ttyUSB0}"
            if command -v esptool.py >/dev/null 2>&1; then
                ESPTOOL=(esptool.py)
            elif command -v esptool >/dev/null 2>&1; then
                ESPTOOL=(esptool)
            else
                ESPTOOL=(python3 -m esptool)
            fi
            FLASH_OFFSET="0x0"
            case "$MCU" in
                esp32) FLASH_OFFSET="0x1000" ;;
            esac
            if [ "$ERASE" = 1 ]; then
                run "${ESPTOOL[@]}" --chip "$MCU" --port "$PORT" erase_flash
            fi
            echo "==> flashing $BOARD_ID on $PORT ($MCU @ $FLASH_OFFSET)"
            run "${ESPTOOL[@]}" --chip "$MCU" --port "$PORT" --baud 460800 \
                write_flash "$FLASH_OFFSET" "$ARTIFACT"
            if [ "$DRY_RUN" = 0 ]; then
                sleep 2
            fi
            ;;
    esac
fi

copy_needed=0
if [ -n "$MAIN" ] || [ "${#EXTRA_FILES[@]}" -gt 0 ]; then
    copy_needed=1
fi

if [ "$copy_needed" = 1 ]; then
    if ! command -v mpremote >/dev/null 2>&1 && [ "$DRY_RUN" = 0 ]; then
        echo "mpremote not found; install it with: pip install mpremote" >&2
        exit 1
    fi
    MPREMOTE=(mpremote)
    if [ -n "$PORT" ]; then
        MPREMOTE+=(connect "$PORT")
    fi

    run_mp() {
        local attempt=0
        while true; do
            if [ "$DRY_RUN" = 1 ]; then
                run "${MPREMOTE[@]}" "$@"
                return 0
            fi
            if "${MPREMOTE[@]}" "$@" >/dev/null 2>&1; then
                return 0
            fi
            attempt=$((attempt + 1))
            if [ "$attempt" -ge 20 ]; then
                echo "mpremote failed after retries: ${MPREMOTE[*]} $*" >&2
                return 1
            fi
            sleep 0.5
        done
    }

    if [ -n "$MAIN" ]; then
        if [ ! -f "$MAIN" ] && [ "$DRY_RUN" = 0 ]; then
            echo "main file not found: $MAIN" >&2
            exit 1
        fi
        echo "==> copying $MAIN -> /main.py"
        run_mp cp "$MAIN" :main.py
    fi
    for spec in "${EXTRA_FILES[@]}"; do
        src="${spec%%:*}"
        if [ "$src" = "$spec" ]; then
            dst="$(basename "$src")"
        else
            dst="${spec#*:}"
        fi
        if [ ! -f "$src" ] && [ "$DRY_RUN" = 0 ]; then
            echo "file not found: $src" >&2
            exit 1
        fi
        dst="${dst#/}"
        case "$dst" in
            */*)
                parent="${dst%/*}"
                echo "==> ensuring /$parent exists"
                run_mp eval "exec('import os\nparts=\"$parent\".split(\"/\")\ncur=\"\"\nfor _part in parts:\n    if not _part:\n        continue\n    cur += \"/\" + _part\n    try:\n        os.mkdir(cur)\n    except OSError:\n        pass\n')"
                ;;
        esac
        echo "==> copying $src -> /$dst"
        run_mp cp "$src" ":$dst"
    done
    echo "==> resetting device"
    run_mp reset
fi

if [ "$DRY_RUN" = 1 ]; then
    echo "[dry-run] done"
fi
