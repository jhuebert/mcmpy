#!/usr/bin/env bash
# Shared board profile metadata helper for build/deploy scripts.

board_meta() {
    local profile="$1" key="$2"
    python3 - "$profile" "$key" <<'PY'
import json
import sys

with open(sys.argv[1], "r") as f:
    print(json.load(f).get(sys.argv[2], ""))
PY
}
