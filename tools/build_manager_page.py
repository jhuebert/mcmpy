#!/usr/bin/env python3
"""Build manager UI artifacts from the regular files in manager/.

The manager UI lives as ordinary source files:
    manager/index.html
    manager/style.css
    manager/app.js
    manager/favicon.svg

This helper produces:
  * a self-contained single HTML file for BLE-only use and release assets
  * a frozen Python asset module for firmware images (generated at build time;
    not committed to the repository)
"""

import argparse
import base64
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_MANAGER_DIR = os.path.join(ROOT, "manager")

STYLE_TAG = '<link rel="stylesheet" href="style.css">'
SCRIPT_TAG = '<script src="app.js"></script>'
FAVICON_TAG = '<link rel="icon" type="image/svg+xml" href="/favicon.svg">'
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
    lowered = (
        assets["index.html"] + assets["style.css"] + assets["app.js"] + assets["favicon.svg"]
    ).lower()
    for marker in FORBIDDEN_MARKERS:
        if marker in lowered:
            raise SystemExit("manager UI must be fully offline; found %r" % marker)
    return assets


def single_file_html(manager_dir=None):
    assets = load_assets(manager_dir)
    html = assets["index.html"].replace(
        STYLE_TAG, "<style>\n" + assets["style.css"] + "</style>"
    )
    html = html.replace(
        SCRIPT_TAG, "<script>\n" + assets["app.js"] + "</script>"
    )
    favicon_b64 = base64.b64encode(assets["favicon.svg"].encode()).decode()
    html = html.replace(
        FAVICON_TAG,
        '<link rel="icon" type="image/svg+xml" href="data:image/svg+xml;base64,'
        + favicon_b64
        + '">',
    )
    return html


def write_single_file(output_path, manager_dir=None):
    html = single_file_html(manager_dir)
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    with open(output_path, "w") as f:
        f.write(html)
    return output_path


def _raw_triple(text):
    if "'''" in text:
        raise SystemExit("manager asset contains a triple single quote")
    if text.endswith("\\"):
        raise SystemExit("manager asset ends with a backslash")
    return "r'''" + text + "'''"


def write_assets_module(target_dir, manager_dir=None):
    """Write _manager_assets.py into target_dir (for freezing into firmware)."""
    assets = load_assets(manager_dir)
    os.makedirs(target_dir, exist_ok=True)
    path = os.path.join(target_dir, "_manager_assets.py")
    lines = [
        "# Generated from manager/index.html, manager/style.css, manager/app.js and manager/favicon.svg.\n",
        "# Do not edit; tools/build_manager_page.py regenerates this for firmware images.\n",
        "INDEX = " + _raw_triple(assets["index.html"]) + "\n",
        "CSS = " + _raw_triple(assets["style.css"]) + "\n",
        "JS = " + _raw_triple(assets["app.js"]) + "\n",
        "FAVICON = " + _raw_triple(assets["favicon.svg"]) + "\n",
    ]
    with open(path, "w") as f:
        f.write("".join(lines))
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output", "-o", help="write the standalone single-file HTML")
    parser.add_argument(
        "--assets-module-dir",
        help="write generated _manager_assets.py into this directory",
    )
    args = parser.parse_args(argv)
    if args.output:
        print(write_single_file(args.output))
    if args.assets_module_dir:
        print(write_assets_module(args.assets_module_dir))
    if not args.output and not args.assets_module_dir:
        parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
