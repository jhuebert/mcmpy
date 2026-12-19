# MicroPython unix-port smoke test for signed app bundles + rollback.
import os
import mcmpy as mesh
from mcmpy._backend import ed25519_public
from mcmpy.bundle import create_bundle, verify_bundle
from mcmpy.distribution import TYPE_START, pack_frame, parse_frame
from mcmpy.supervisor import Supervisor

BASE = "/tmp/opencode/mpy-ota-smoke"


def rmtree(path):
    try:
        names = os.listdir(path)
    except OSError:
        try:
            os.remove(path)
        except OSError:
            pass
        return
    for name in names:
        rmtree(path + "/" + name)
    try:
        os.rmdir(path)
    except OSError:
        pass


rmtree(BASE)
os.mkdir(BASE)
src = BASE + "/src"
os.mkdir(src)
apps = BASE + "/apps"
os.mkdir(apps)

seed = bytes(range(32))
pub = ed25519_public(seed)
manifest = {
    "name": "demo",
    "version": "1.0.0",
    "api_version": 1,
    "entry": "main.py",
    "enabled": True,
    "capabilities": [],
    "channels": [],
    "description": "mpy ota demo",
}


def write_version(v):
    with open(src + "/main.py", "w") as f:
        f.write(
            "import mcmpy as mesh\n\n"
            "@mesh.command('version')\n"
            "def version(args):\n"
            "    return %r\n" % v
        )


write_version("v1")
b1 = create_bundle(src, manifest, seed=seed)
verified = verify_bundle(b1, [pub])
assert verified["manifest"]["name"] == "demo" and "main.py" in verified["files"]

rt = mesh.Runtime(name="mpy-ota", seed=bytes(range(32, 64)))
rt.start(0)
sup = Supervisor(
    rt,
    apps_dir=apps,
    state_path=BASE + "/state.bin",
    settle_seconds=0,
    auto_save_seconds=0,
    trusted_signers=[pub],
)
sup.load_all()
res = sup.install_bundle(b1)
assert res["status"] == "loaded" and res["version"] == "1.0.0", res
assert rt.run_command("version") == "v1"

manifest2 = dict(manifest)
manifest2["version"] = "2.0.0"
write_version("v2")
b2 = create_bundle(src, manifest2, seed=seed)
res = sup.install_bundle(b2)
assert res["status"] == "loaded" and res["version"] == "2.0.0", res
assert rt.run_command("version") == "v2"
assert sup.rollback_app("demo") == "rolled back demo"
assert rt.run_command("version") == "v1"
assert sup.records["demo"].manifest["version"] == "1.0.0"

# Wrong signer rejected.
bad = bytearray(b2)
bad[-1] ^= 1
try:
    sup.install_bundle(bytes(bad))
    raise AssertionError("tampered bundle accepted")
except ValueError:
    pass

frame = pack_frame(TYPE_START, 5, 0, 2, 100, b"12345678", 9, b"\x01\x02")
parsed = parse_frame(frame)
assert parsed["type"] == TYPE_START and parsed["xfer_id"] == 5
assert parsed["payload"] == b"\x01\x02" and parsed["total_len"] == 100

rmtree(BASE)
print("MicroPython OTA bundle smoke test: OK")
