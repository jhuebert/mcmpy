#!/usr/bin/env python3
"""Build release app bundles and the local manager page.

Outputs to dist/ by default:
    mcmpy-app-<id>-<version>.zip      installable apps from apps/ (compiled to .mpy)
    mcmpy-manager.html                local manager UI for BLE-only use

Usage:
    tools/build_app_bundles.py [--output-dir dist]
"""

import argparse
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

from package_app import package_app  # noqa: E402
from build_manager_page import write_single_file  # noqa: E402


def _bundle_dirs(base):
    if not os.path.isdir(base):
        return []
    out = []
    for name in sorted(os.listdir(base)):
        path = os.path.join(base, name)
        if os.path.isfile(os.path.join(path, "app.json")):
            out.append(path)
    return out


def build(output_dir):
    output_dir = os.path.abspath(output_dir)
    os.makedirs(output_dir, exist_ok=True)
    built = []
    for app_dir in _bundle_dirs(os.path.join(ROOT, "apps")):
        tmp = tempfile.mkdtemp(prefix="mcmpy-bundle-")
        try:
            manifest, tmp_out, _count = package_app(
                app_dir, os.path.join(tmp, "bundle.zip"), compile_mpy=True
            )
            name = "mcmpy-app-%s-%s.zip" % (manifest["id"], manifest["version"])
            dest = os.path.join(output_dir, name)
            shutil.copyfile(tmp_out, dest)
            built.append(dest)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    manager_html = write_single_file(os.path.join(output_dir, "mcmpy-manager.html"))
    built.append(manager_html)
    return built


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output-dir", default=os.path.join(ROOT, "dist"))
    args = parser.parse_args(argv)
    built = build(args.output_dir)
    for path in built:
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
