#!/usr/bin/env bash
# Set the mcmpy version in the SDK constants and the C kernel header.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if [ $# -ne 1 ]; then
    echo "usage: tools/bump_version.sh X.Y.Z" >&2
    exit 2
fi
VERSION="$1"
if [[ ! "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "version must be X.Y.Z: $VERSION" >&2
    exit 2
fi

python3 - "$ROOT" "$VERSION" <<'PY'
import os
import re
import sys

root, version = sys.argv[1], sys.argv[2]
targets = (
    ("sdk/mcmpy/_constants.py", r'^VERSION = "[^"]*"$', 'VERSION = "%s"' % version),
    ("include/mcmpy.h", r'^#define MCMPY_VERSION "[^"]*"$', '#define MCMPY_VERSION "%s"' % version),
)
updates = []
for rel, pattern, replacement in targets:
    path = os.path.join(root, rel)
    with open(path, "r") as f:
        text = f.read()
    if len(re.findall(pattern, text, flags=re.MULTILINE)) != 1:
        sys.stderr.write(
            "error: expected exactly one line matching %s in %s\n" % (pattern, rel)
        )
        sys.exit(1)
    updates.append((path, re.sub(pattern, replacement, text, count=1, flags=re.MULTILINE)))

for path, text in updates:
    with open(path, "w") as f:
        f.write(text)
PY
