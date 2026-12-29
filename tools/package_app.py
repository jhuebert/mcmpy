#!/usr/bin/env python3
"""Package an app directory into a manager-installable zip bundle.

Usage:
    tools/package_app.py apps/repeater
    tools/package_app.py examples/repeater --no-mpy --output dist/my-repeater.zip

The directory must contain app.json and its extensionless entry script
(main.py for entry "main"). The manifest files list is the complete packaging
recipe; unlisted files are never included. Python files are compiled to .mpy by
default; pass --no-mpy to keep sources. Files marked "compress": true are
gzipped and installed with a .gz suffix.
"""

import argparse
import ast
import os
import subprocess
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS_DIR = os.path.join(ROOT, "tools")
sys.path.insert(0, os.path.join(ROOT, "sdk"))
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

from _asset_gzip import compress as gzip_compress  # noqa: E402
from mcmpy import _apps  # noqa: E402

_ALLOWED_IMPORTS = set((
    "mcmpy", "os", "sys", "time", "math", "json", "ujson", "struct", "gc",
    "binascii", "hashlib", "errno", "re", "collections", "asyncio", "socket",
    "ssl", "select", "io", "array", "random", "machine", "network", "esp",
    "esp32", "bluetooth", "ubluetooth", "_thread", "micropython", "builtins",
    "functools", "itertools", "operator", "string", "stat", "types",
    "weakref", "heapq", "utime", "uos", "usys", "ustruct", "ubinascii",
    "uhashlib", "ure", "ucollections", "uasyncio", "usocket", "ussl",
    "uselect", "uio", "uarray", "urandom", "umachine", "unetwork",
    "utimeq", "deflate", "zlib", "vfs", "framebuf", "onewire", "neopixel",
    "ds18x20", "ntptime", "websocket", "webreq", "urequests",
))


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


def _source_path(app_dir, rel):
    path = os.path.join(app_dir, *rel.split("/"))
    if not os.path.isfile(path):
        raise SystemExit("listed file is missing: %s" % rel)
    return path


def check_app_imports(app_id, app_dir, files):
    """Reject imports outside the app package or the frozen SDK/platform."""
    allowed = set(_ALLOWED_IMPORTS)
    allowed.add(app_id)
    for item in files:
        rel = item["path"]
        if not rel.endswith(".py"):
            continue
        path = _source_path(app_dir, rel)
        try:
            with open(path, "r") as f:
                tree = ast.parse(f.read(), rel)
        except SyntaxError as exc:
            raise SystemExit("app module %s has invalid Python syntax: %s" % (rel, exc))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    continue
                if node.module:
                    names = [node.module.split(".")[0]]
            for name in names:
                if name not in allowed:
                    raise SystemExit(
                        "app module %s imports outside app package: %s" % (rel, name)
                    )


def package_app(app_dir, output=None, compile_mpy=True, mpy_cross=None):
    app_dir = os.path.abspath(app_dir)
    if not os.path.isdir(app_dir):
        raise SystemExit("not a directory: %s" % app_dir)
    manifest = _apps.validate_manifest(_apps.load_manifest(app_dir))
    _source_path(app_dir, manifest["entry"] + ".py")
    for item in manifest["files"]:
        _source_path(app_dir, item["path"])
    check_app_imports(manifest["id"], app_dir, manifest["files"])
    if output is None:
        output = os.path.join(
            ROOT,
            "dist",
            "mcmpy-app-%s-%s.zip" % (manifest["id"], manifest["version"]),
        )
    os.makedirs(os.path.dirname(os.path.abspath(output)), exist_ok=True)
    files = manifest["files"]
    needs_compile = compile_mpy and any(
        item["path"].endswith(".py") for item in files
    )
    compiler = find_mpy_cross(mpy_cross) if needs_compile else None
    manifest_path = os.path.join(app_dir, _apps.MANIFEST_NAME)
    with tempfile.TemporaryDirectory(prefix="mcmpy-mpy-") as tmp:
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.write(manifest_path, _apps.MANIFEST_NAME)
            for index, item in enumerate(files):
                rel = item["path"]
                path = _source_path(app_dir, rel)
                if compile_mpy and rel.endswith(".py"):
                    arcname = rel[:-3] + ".mpy"
                    out_path = os.path.join(tmp, "out-%d.mpy" % index)
                    compile_file(compiler, path, out_path, rel)
                    zf.write(out_path, arcname)
                elif item["compress"]:
                    with open(path, "rb") as f:
                        raw = f.read()
                    packed = gzip_compress(raw)
                    if len(packed) < len(raw):
                        zf.writestr(rel + ".gz", packed, compress_type=zipfile.ZIP_STORED)
                    else:
                        zf.write(path, rel)
                else:
                    zf.write(path, rel)
    return manifest, output, 1 + len(files)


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
