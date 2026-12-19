#!/usr/bin/env python3
"""Create or verify a signed mcmpy app bundle (.mcb).

Usage:
    tools/make_bundle.py make APP_DIR [MANIFEST.json] --seed HEX --out FILE
    tools/make_bundle.py verify BUNDLE.mcb --signer HEX

MANIFEST.json defaults to APP_DIR/app.json.
"""
import json
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

from mcmpy._backend import ed25519_public  # noqa: E402
from mcmpy.bundle import ZERO_SIG, create_bundle, parse_bundle, verify_bundle  # noqa: E402


def _args(argv):
    pos = []
    opts = {}
    i = 0
    while i < len(argv):
        a = argv[i]
        if a.startswith("--"):
            if i + 1 >= len(argv):
                raise SystemExit("missing value for " + a)
            opts[a[2:]] = argv[i + 1]
            i += 2
        else:
            pos.append(a)
            i += 1
    return pos, opts


def main(argv):
    pos, opts = _args(argv)
    if not pos:
        raise SystemExit(__doc__)
    cmd = pos[0]
    if cmd == "make":
        if len(pos) < 2:
            raise SystemExit(__doc__)
        app_dir = pos[1]
        manifest_path = pos[2] if len(pos) > 2 else os.path.join(app_dir, "app.json")
        with open(manifest_path, "r") as f:
            manifest = json.loads(f.read())
        seed_hex = opts.get("seed")
        seed = bytes.fromhex(seed_hex) if seed_hex else None
        if seed is not None and len(seed) != 32:
            raise SystemExit("--seed must be 32 bytes hex (64 chars)")
        data = create_bundle(app_dir, manifest, seed=seed)
        out = opts.get("out") or (manifest.get("name", "app") + "-" + manifest.get("version", "0") + ".mcb")
        with open(out, "wb") as f:
            f.write(data)
        print("wrote %s (%d bytes)" % (out, len(data)))
        if seed is not None:
            print("signer:", ed25519_public(seed).hex())
        else:
            print("unsigned bundle")
        return 0
    if cmd == "verify":
        if len(pos) < 2:
            raise SystemExit(__doc__)
        with open(pos[1], "rb") as f:
            data = f.read()
        signer_hex = opts.get("signer")
        if signer_hex:
            res = verify_bundle(data, [bytes.fromhex(signer_hex)])
            unsigned = False
            signer = res["signer"].hex()
        else:
            parsed = parse_bundle(data)
            res = {"manifest": parsed["manifest"], "files": parsed["files"]}
            unsigned = parsed["signature"] == ZERO_SIG
            signer = "- (not checked)" if not unsigned else "-"
        m = res["manifest"]
        print(
            "valid: %s %s (%s) signer=%s files=%d"
            % (
                m.get("name"),
                m.get("version"),
                "unsigned" if unsigned else "signed",
                signer,
                len(res["files"]),
            )
        )
        return 0
    raise SystemExit(__doc__)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
