#!/usr/bin/env python3
"""Build shared app browser assets from the regular files in webui/.

The shared assets live as ordinary source files:
    webui/mcmpy-ui.css
    webui/mcmpy-ui.js
    webui/icon-sprite.svg

This helper produces a frozen Python asset module for firmware images
(generated at build time; not committed to the repository).
"""

import argparse
import os

from _asset_gzip import compress as gzip_compress

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_WEBUI_DIR = os.path.join(ROOT, "webui")
FORBIDDEN_MARKERS = ("https://", "cdn.", "googleapis", "unpkg", "jsdelivr")


def load_assets(webui_dir=None):
    webui_dir = os.path.abspath(webui_dir or DEFAULT_WEBUI_DIR)
    assets = {}
    for name in ("mcmpy-ui.css", "mcmpy-ui.js", "icon-sprite.svg"):
        with open(os.path.join(webui_dir, name), "r") as f:
            assets[name] = f.read()
    lowered = "".join(assets.values()).lower()
    for marker in FORBIDDEN_MARKERS:
        if marker in lowered:
            raise SystemExit("shared app UI must be fully offline; found %r" % marker)
    return assets


def write_assets_module(target_dir, webui_dir=None):
    """Write _webui_assets.py into target_dir (for freezing into firmware)."""
    assets = load_assets(webui_dir)
    os.makedirs(target_dir, exist_ok=True)
    path = os.path.join(target_dir, "_webui_assets.py")
    lines = [
        "# Generated from webui/mcmpy-ui.css, webui/mcmpy-ui.js and webui/icon-sprite.svg.\n",
        "# Do not edit; tools/build_webui_assets.py regenerates this for firmware images.\n",
        "CSS = " + repr(gzip_compress(assets["mcmpy-ui.css"].encode())) + "\n",
        "JS = " + repr(gzip_compress(assets["mcmpy-ui.js"].encode())) + "\n",
        "ICONS = " + repr(assets["icon-sprite.svg"].encode()) + "\n",
    ]
    with open(path, "w") as f:
        f.write("".join(lines))
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--assets-module-dir",
        help="write generated _webui_assets.py into this directory",
    )
    args = parser.parse_args(argv)
    if args.assets_module_dir:
        print(write_assets_module(args.assets_module_dir))
    else:
        parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())