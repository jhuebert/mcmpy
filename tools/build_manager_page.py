#!/usr/bin/env python3
"""Build manager UI artifacts from the regular files in manager/.

The manager UI lives as ordinary source files:
    manager/index.html
    manager/style.css
    manager/app.js
    manager/favicon.svg

This helper produces a frozen Python asset module for firmware images
(generated at build time; not committed to the repository).
"""

import argparse
import os

from _asset_gzip import compress as gzip_compress

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_MANAGER_DIR = os.path.join(ROOT, "manager")

STYLE_TAG = '<link rel="stylesheet" href="style.css">'
SCRIPT_TAG = '<script src="app.js"></script>'
FAVICON_TAG = '<link rel="icon" type="image/svg+xml" href="/favicon.svg">'
SHARED_CSS_TAG = '<link rel="stylesheet" href="/mcmpy-ui.css">'
SHARED_JS_TAG = '<script src="/mcmpy-ui.js"></script>'
FORBIDDEN_MARKERS = ("https://", "cdn.", "googleapis", "unpkg", "jsdelivr")


def load_assets(manager_dir=None):
    manager_dir = os.path.abspath(manager_dir or DEFAULT_MANAGER_DIR)
    assets = {}
    for name in ("index.html", "style.css", "app.js", "favicon.svg"):
        path = os.path.join(manager_dir, name)
        with open(path, "r") as f:
            text = f.read()
        assets[name] = text
    if STYLE_TAG not in assets["index.html"]:
        raise SystemExit("manager/index.html must reference style.css")
    if SCRIPT_TAG not in assets["index.html"]:
        raise SystemExit("manager/index.html must reference app.js")
    if FAVICON_TAG not in assets["index.html"]:
        raise SystemExit("manager/index.html must reference favicon.svg")
    if SHARED_CSS_TAG not in assets["index.html"]:
        raise SystemExit("manager/index.html must reference /mcmpy-ui.css")
    if SHARED_JS_TAG not in assets["index.html"]:
        raise SystemExit("manager/index.html must reference /mcmpy-ui.js")
    lowered = (
        assets["index.html"] + assets["style.css"] + assets["app.js"] + assets["favicon.svg"]
    ).lower()
    for marker in FORBIDDEN_MARKERS:
        if marker in lowered:
            raise SystemExit("manager UI must be fully offline; found %r" % marker)
    return assets


def write_assets_module(target_dir, manager_dir=None):
    """Write _manager_assets.py into target_dir (for freezing into firmware)."""
    assets = load_assets(manager_dir)
    os.makedirs(target_dir, exist_ok=True)
    path = os.path.join(target_dir, "_manager_assets.py")
    lines = [
        "# Generated from manager/index.html, manager/style.css, manager/app.js and manager/favicon.svg.\n",
        "# Do not edit; tools/build_manager_page.py regenerates this for firmware images.\n",
        "INDEX = " + repr(gzip_compress(assets["index.html"].encode())) + "\n",
        "CSS = " + repr(gzip_compress(assets["style.css"].encode())) + "\n",
        "JS = " + repr(gzip_compress(assets["app.js"].encode())) + "\n",
        "FAVICON = " + repr(assets["favicon.svg"].encode()) + "\n",
    ]
    with open(path, "w") as f:
        f.write("".join(lines))
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--assets-module-dir",
        help="write generated _manager_assets.py into this directory",
    )
    args = parser.parse_args(argv)
    if args.assets_module_dir:
        print(write_assets_module(args.assets_module_dir))
    else:
        parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
