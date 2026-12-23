#!/usr/bin/env python3
"""Package an app directory into a manager-installable zip bundle.

Usage:
    tools/package_app.py apps/webui
    tools/package_app.py apps/repeater --no-mpy --output dist/my-repeater.zip

The directory must contain app.json and its extensionless entry script
(main.py for entry "main"). Files are stored at the zip root (app.json at the
top), excluding a top-level app README.md, Python caches and editor files.
Python files are compiled to .mpy by default; pass --no-mpy to keep sources.
"""

import argparse
import os
import subprocess
import sys
import tempfile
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


def find_mpy_cross(explicit=None):
    candidate = explicit or os.environ.get("MPY_CROSS")
    if candidate:
        if not os.path.isfile(candidate):
            raise SystemExit("mpy-cross not found: %s" % candidate)
        return candidate
    helper = os.path.join(ROOT, "tools", "build_mpy_cross.sh")
    res = subprocess.run([helper], capture_output=True, text=True)
    if res.returncode != 0:
        detail = (res.stderr or res.stdout).strip()
        message = "failed to build mpy-cross"
        if detail:
            message += ": " + detail
        raise SystemExit(message)
    lines = [line.strip() for line in res.stdout.splitlines() if line.strip()]
    if not lines or not os.path.isfile(lines[-1]):
        raise SystemExit("build_mpy_cross.sh did not report a valid mpy-cross path")
    return lines[-1]


def compile_file(mpy_cross, src, out, rel):
    res = subprocess.run(
        [mpy_cross, "-s", rel, "-o", out, src],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        detail = (res.stderr or res.stdout).strip()
        message = "mpy-cross failed for %s" % rel
        if detail:
            message += ": " + detail
        raise SystemExit(message)


def package_app(app_dir, output=None, compile_mpy=True, mpy_cross=None):
    app_dir = os.path.abspath(app_dir)
    if not os.path.isdir(app_dir):
        raise SystemExit("not a directory: %s" % app_dir)
    manifest = _apps.validate_manifest(_apps.load_manifest(app_dir))
    entry_path = _apps.resolve_entry_path(app_dir, manifest["entry"])
    if not entry_path or not entry_path.endswith(".py"):
        raise SystemExit("app entry is missing: %s.py" % manifest["entry"])
    if output is None:
        output = os.path.join(
            ROOT,
            "dist",
            "mcmpy-app-%s-%s.zip" % (manifest["id"], manifest["version"]),
        )
    os.makedirs(os.path.dirname(os.path.abspath(output)), exist_ok=True)
    compiler = find_mpy_cross(mpy_cross) if compile_mpy else None
    files = collect_files(app_dir)
    with tempfile.TemporaryDirectory(prefix="mcmpy-mpy-") as tmp:
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as zf:
            for index, (rel, path) in enumerate(files):
                if compile_mpy and rel.endswith(".py"):
                    arcname = rel[:-3] + ".mpy"
                    out_path = os.path.join(tmp, "out-%d.mpy" % index)
                    compile_file(compiler, path, out_path, rel)
                    zf.write(out_path, arcname)
                else:
                    zf.write(path, rel)
    return manifest, output, len(files)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("app_dir", help="app directory containing app.json")
    parser.add_argument("--output", "-o", help="output zip path")
    parser.add_argument(
        "--no-mpy",
        action="store_false",
        dest="compile_mpy",
        default=True,
        help="keep .py sources instead of compiling to .mpy",
    )
    parser.add_argument(
        "--mpy-cross",
        help="path to mpy-cross (defaults to MPY_CROSS or the pinned build)",
    )
    args = parser.parse_args(argv)
    manifest, output, count = package_app(
        args.app_dir,
        args.output,
        compile_mpy=args.compile_mpy,
        mpy_cross=args.mpy_cross,
    )
    print("packaged %s %s (%d files): %s" % (manifest["id"], manifest["version"], count, output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
