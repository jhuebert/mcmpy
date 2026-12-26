#!/usr/bin/env python3
"""Package an ESP32 app image into an mcmpy firmware OTA file.

Usage:
    tools/package_ota.py --board xiao_s3_wio \
        --image build/image-xiao_s3_wio/micropython.bin \
        --output dist/mcmpy-xiao_s3_wio.ota

The output is a versioned header plus the raw app image. The board id must
match the device profile exactly; the firmware version defaults to VERSION in
sdk/mcmpy/_constants.py.
"""

import argparse
import hashlib
import importlib.util
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_format_module():
    path = os.path.join(ROOT, "sdk", "mcmpy", "_ota_format.py")
    spec = importlib.util.spec_from_file_location("mcmpy_ota_format", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _default_version():
    path = os.path.join(ROOT, "sdk", "mcmpy", "_constants.py")
    spec = importlib.util.spec_from_file_location("mcmpy_constants", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.VERSION


def package(board, version, image_path, output_path):
    fmt = _load_format_module()
    with open(image_path, "rb") as f:
        payload = f.read()
    if not payload:
        raise ValueError("firmware image is empty: %s" % image_path)
    if payload[0] != 0xE9:
        raise ValueError("not an ESP32 app image: %s" % image_path)
    sha256 = hashlib.sha256(payload).digest()
    header = fmt.pack_header(board, version, len(payload), sha256)
    parent = os.path.dirname(output_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(output_path, "wb") as f:
        f.write(header)
        f.write(payload)
    return len(header), len(payload)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--board", required=True, help="exact board profile id")
    parser.add_argument("--image", required=True, help="ESP32 micropython.bin")
    parser.add_argument("--output", required=True, help="output .ota path")
    parser.add_argument("--version", default="", help="firmware version string")
    args = parser.parse_args(argv)
    version = args.version or _default_version()
    try:
        header_len, payload_len = package(
            args.board, version, args.image, args.output
        )
    except (OSError, ValueError) as exc:
        print("package_ota: %s" % exc, file=sys.stderr)
        return 1
    print(
        "==> ota: %s (%d byte header + %d byte image)"
        % (args.output, header_len, payload_len)
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
