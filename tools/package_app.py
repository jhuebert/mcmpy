#!/usr/bin/env python3
"""Package an app directory into a manager-installable zip bundle.

Usage:
    tools/package_app.py apps/webui
    tools/package_app.py apps/repeater --output dist/my-repeater.zip

The directory must contain app.json and its entry script. Files are stored at
the zip root (app.json at the top), excluding a top-level app README.md, Python
caches and editor files.
"""

import argparse
import json
import os
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

from mcmpy import _apps  # noqa: E402

SKIP_DIRS = frozenset(("__pycache__", ".git"))
SKIP_SUFFIXES = (".pyc", ".pyo", ".mpy", ".uploading", ".tmp")
SKIP_FILES = frozenset((".DS_Store", "Thumbs.db"))


def collect_files(app_dir):
    files = []
    for current, dirs, names in os.walk(app_dir):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(names):
            if os.path.abspath(current) == app_dir and name == "README.md":
                continue
            if name in SKIP_FILES or name.endswith(SKIP_SUFFIXES):
                continue
            path = os.path.join(current, name)
            rel = os.path.relpath(path, app_dir).replace(os.sep, "/")
            files.append((rel, path))
    files.sort(key=lambda item: (item[0] != "app.json", item[0]))
    return files


def package_app(app_dir, output=None):
    app_dir = os.path.abspath(app_dir)
    if not os.path.isdir(app_dir):
        raise SystemExit("not a directory: %s" % app_dir)
    manifest = _apps.validate_manifest(_apps.load_manifest(app_dir))
    entry_path = os.path.join(app_dir, manifest["entry"])
    if not os.path.isfile(entry_path):
        raise SystemExit("app entry is missing: %s" % manifest["entry"])
    if output is None:
        output = os.path.join(
            ROOT,
            "dist",
            "mcmpy-app-%s-%s.zip" % (manifest["id"], manifest["version"]),
        )
    os.makedirs(os.path.dirname(os.path.abspath(output)), exist_ok=True)
    files = collect_files(app_dir)
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel, path in files:
            zf.write(path, rel)
    return manifest, output, len(files)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("app_dir", help="app directory containing app.json")
    parser.add_argument("--output", "-o", help="output zip path")
    args = parser.parse_args(argv)
    manifest, output, count = package_app(args.app_dir, args.output)
    print("packaged %s %s (%d files): %s" % (manifest["id"], manifest["version"], count, output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
