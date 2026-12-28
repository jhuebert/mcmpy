#!/usr/bin/env python3
"""Host-side smoke test for packaged .py and .mpy app bundles.

Runs after the MicroPython unix build has created mpy-cross. Packages the same
small app as source and compiled zips, extracts each, and runs the compiled and
source entries under the unix port.
"""

import os
import subprocess
import sys
import tempfile
import zipfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

from package_app import package_app  # noqa: E402


def make_source_app(app_dir, marker):
    os.makedirs(app_dir)
    with open(os.path.join(app_dir, "app.json"), "w") as f:
        f.write(
            '{"id":"demo","name":"Demo","version":"1.0","api_version":1,'
            '"entry":"main","files":[{"path":"__init__.py"},{"path":"main.py"},'
            '{"path":"helper.py"}]}'
        )
    with open(os.path.join(app_dir, "__init__.py"), "w") as f:
        f.write("")
    with open(os.path.join(app_dir, "main.py"), "w") as f:
        f.write(
            "from demo import helper\n"
            "def setup(app):\n"
            "    app.cfg_dir = app.config_dir()\n"
            "    with open(%r, 'w') as fh:\n"
            "        fh.write('%%s|%%s|%%s' %% (__name__, helper.VALUE, __file__))\n"
            % marker
        )
    with open(os.path.join(app_dir, "helper.py"), "w") as f:
        f.write("VALUE = 42\n")


def extract_zip(zip_path, apps_dir):
    app_dir = os.path.join(apps_dir, "demo")
    os.makedirs(app_dir)
    with zipfile.ZipFile(zip_path) as zf:
        for name in zf.namelist():
            target = os.path.join(app_dir, name)
            parent = os.path.dirname(target)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(target, "wb") as f:
                f.write(zf.read(name))


def run_entry(mpy_bin, apps_dir, marker, config_root, kind):
    res = subprocess.run(
        [
            mpy_bin,
            os.path.join(ROOT, "tests", "mpy_app_entry_smoke.py"),
            apps_dir,
            marker,
            config_root,
            kind,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise AssertionError(
            "%s app entry failed (%d):\n%s\n%s"
            % (kind, res.returncode, res.stdout, res.stderr)
        )


def main():
    mpy_bin = os.environ.get("MCMPY_MPY", os.path.join(ROOT, "build", "micropython"))
    if not os.path.isfile(mpy_bin):
        raise SystemExit("missing MicroPython unix binary: %s" % mpy_bin)
    with tempfile.TemporaryDirectory(prefix="mcmpy-app-bundle-") as tmp:
        for kind in ("mpy", "py"):
            case_dir = os.path.join(tmp, kind)
            os.makedirs(case_dir)
            marker = os.path.join(case_dir, "marker.txt")
            source_dir = os.path.join(case_dir, "src")
            make_source_app(source_dir, marker)
            zip_path = os.path.join(case_dir, "bundle.zip")
            package_app(source_dir, zip_path, compile_mpy=(kind == "mpy"))
            with zipfile.ZipFile(zip_path) as zf:
                names = set(zf.namelist())
                if kind == "mpy":
                    assert "__init__.mpy" in names and "main.mpy" in names and "helper.mpy" in names, names
                    assert "__init__.py" not in names and "main.py" not in names and "helper.py" not in names, names
                else:
                    assert "__init__.py" in names and "main.py" in names and "helper.py" in names, names
                    assert "__init__.mpy" not in names and "main.mpy" not in names and "helper.mpy" not in names, names
            apps_dir = os.path.join(case_dir, "apps")
            extract_zip(zip_path, apps_dir)
            config_root = os.path.join(case_dir, "config")
            os.makedirs(config_root)
            run_entry(mpy_bin, apps_dir, marker, config_root, kind)
    print("MicroPython app bundle smoke test: OK")


if __name__ == "__main__":
    main()
