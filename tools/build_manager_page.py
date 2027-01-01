#!/usr/bin/env python3
"""Build frozen UI artifacts from the regular files in manager/ and launcher/.

The core page UIs live as ordinary source files:
    manager/index.html, style.css, app.js, favicon.svg
    launcher/index.html, style.css, app.js, favicon.svg

This helper produces frozen Python asset modules for firmware images
(generated at build time; not committed to the repository).
"""

import argparse
import os

from _asset_gzip import compress as gzip_compress

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_MANAGER_DIR = os.path.join(ROOT, "manager")
DEFAULT_LAUNCHER_DIR = os.path.join(ROOT, "launcher")

STYLE_TAG = '<link rel="stylesheet" href="style.css">'
SCRIPT_TAG = '<script src="app.js"></script>'
FAVICON_TAG = '<link rel="icon" type="image/svg+xml" href="/favicon.svg">'
SHARED_CSS_TAG = '<link rel="stylesheet" href="/mcmpy-ui.css">'
SHARED_JS_TAG = '<script src="/mcmpy-ui.js"></script>'
FORBIDDEN_MARKERS = ("https://", "cdn.", "googleapis", "unpkg", "jsdelivr")
_ASSET_NAMES = ("index.html", "style.css", "app.js", "favicon.svg")


def load_page_assets(page_dir, label):
    page_dir = os.path.abspath(page_dir)
    assets = {}
    for name in _ASSET_NAMES:
        path = os.path.join(page_dir, name)
        with open(path, "r") as f:
            text = f.read()
        assets[name] = text
    if STYLE_TAG not in assets["index.html"]:
        raise SystemExit("%s/index.html must reference style.css" % label)
    if SCRIPT_TAG not in assets["index.html"]:
        raise SystemExit("%s/index.html must reference app.js" % label)
    if FAVICON_TAG not in assets["index.html"]:
        raise SystemExit("%s/index.html must reference favicon.svg" % label)
    if SHARED_CSS_TAG not in assets["index.html"]:
        raise SystemExit("%s/index.html must reference /mcmpy-ui.css" % label)
    if SHARED_JS_TAG not in assets["index.html"]:
        raise SystemExit("%s/index.html must reference /mcmpy-ui.js" % label)
    lowered = "".join(assets.values()).lower()
    for marker in FORBIDDEN_MARKERS:
        if marker in lowered:
            raise SystemExit("%s UI must be fully offline; found %r" % (label, marker))
    return assets


def load_assets(manager_dir=None):
    return load_page_assets(manager_dir or DEFAULT_MANAGER_DIR, "manager")


def load_launcher_assets(launcher_dir=None):
    return load_page_assets(launcher_dir or DEFAULT_LAUNCHER_DIR, "launcher")


def _write_module(target_dir, assets, module_name, source_name, tool_name):
    os.makedirs(target_dir, exist_ok=True)
    path = os.path.join(target_dir, module_name + ".py")
    lines = [
        "# Generated from %s/index.html, style.css, app.js and favicon.svg.\n" % source_name,
        "# Do not edit; %s regenerates this for firmware images.\n" % tool_name,
        "INDEX = " + repr(gzip_compress(assets["index.html"].encode())) + "\n",
        "CSS = " + repr(gzip_compress(assets["style.css"].encode())) + "\n",
        "JS = " + repr(gzip_compress(assets["app.js"].encode())) + "\n",
        "FAVICON = " + repr(assets["favicon.svg"].encode()) + "\n",
    ]
    with open(path, "w") as f:
        f.write("".join(lines))
    return path


def write_assets_module(target_dir, manager_dir=None):
    """Write _manager_assets.py into target_dir (for freezing into firmware)."""
    assets = load_assets(manager_dir)
    return _write_module(
        target_dir, assets, "_manager_assets", "manager", "tools/build_manager_page.py"
    )


def write_launcher_assets_module(target_dir, launcher_dir=None):
    """Write _launcher_assets.py into target_dir (for freezing into firmware)."""
    assets = load_launcher_assets(launcher_dir)
    return _write_module(
        target_dir, assets, "_launcher_assets", "launcher", "tools/build_manager_page.py"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--assets-module-dir",
        help="write generated _manager_assets.py into this directory",
    )
    parser.add_argument(
        "--launcher-assets-module-dir",
        help="write generated _launcher_assets.py into this directory",
    )
    args = parser.parse_args(argv)
    wrote = False
    if args.assets_module_dir:
        print(write_assets_module(args.assets_module_dir))
        wrote = True
    if args.launcher_assets_module_dir:
        print(write_launcher_assets_module(args.launcher_assets_module_dir))
        wrote = True
    if not wrote:
        parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
