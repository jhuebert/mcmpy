#!/usr/bin/env bash
# Shared MicroPython checkout helper: pins builds to micropython.version.

micropython_pinned_version() {
    local root="$1"
    tr -d ' \t\r\n' < "$root/micropython.version"
}

# ensure_micropython <root> <checkout-dir>: clone or verify the pinned tag.
ensure_micropython() {
    local root="$1" dir="$2" ver
    ver="$(micropython_pinned_version "$root")"
    if [ -z "$ver" ]; then
        echo "micropython.version is empty" >&2
        exit 1
    fi
    if [ ! -d "$dir/.git" ]; then
        mkdir -p "$(dirname "$dir")"
        echo "==> cloning MicroPython $ver into $dir"
        git clone --depth 1 --branch "$ver" \
            https://github.com/micropython/micropython.git "$dir"
        return 0
    fi
    local current
    current="$(git -C "$dir" describe --tags --exact-match 2>/dev/null || true)"
    if [ "$current" != "$ver" ]; then
        echo "error: $dir is at MicroPython '${current:-unknown}', expected $ver (from micropython.version)." >&2
        echo "       Check out $ver there, or unset MICROPYTHON_DIR to let the build clone the pinned release." >&2
        exit 1
    fi
}

# ensure_mpy_submodules <checkout-dir> <submodule-path>...
ensure_mpy_submodules() {
    local dir="$1"; shift
    if [ $# -eq 0 ]; then
        return 0
    fi
    if (cd "$dir" && git submodule status -- "$@" 2>/dev/null | grep -q '^-'); then
        echo "==> initialising MicroPython submodules: $*"
        (cd "$dir" && git submodule update --init --depth 1 "$@")
    fi
}
