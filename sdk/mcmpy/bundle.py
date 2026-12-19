"""Signed app bundles (OTA / local install) with rollback.

Binary format (little-endian):

    magic      4 bytes  b"MCB1"
    mlen       u16      JSON manifest length
    manifest   mlen     UTF-8 JSON (app manifest + "files" metadata map)
    plen       u32      concatenated file payload length
    payload    plen     file bytes in sorted relative-path order
    signature  64 bytes Ed25519 over everything before the signature
                        (all-zero signature = unsigned bundle)

The manifest's ``files`` map is ``{"rel/path.py": {"size": N, "sha256": HEX}}``.
Installs are staged and swapped into ``/apps/<name>`` with the previous
directory kept as ``.<name>.prev`` for rollback. Paths are validated against
traversal and payloads are checked against sizes and SHA-256 digests.
"""

import hashlib
import os
import struct

try:
    import json
except ImportError:  # older MicroPython builds
    import ujson as json

try:
    import binascii

    def _hexlify(data):
        return binascii.hexlify(bytes(data)).decode()

except ImportError:  # pragma: no cover
    def _hexlify(data):
        return bytes(data).hex()


from ._backend import ed25519_sign as _ed25519_sign
from ._backend import ed25519_verify as _ed25519_verify
from ._constants import API_VERSION

BUNDLE_MAGIC = b"MCB1"
BUNDLE_EXT = ".mcb"
SIGNATURE_SIZE = 64
MAX_MANIFEST_SIZE = 8192
MAX_PAYLOAD_SIZE = 256 * 1024
ZERO_SIG = b"\x00" * SIGNATURE_SIZE


def _sha256(data):
    return hashlib.sha256(bytes(data)).digest()


def _sha256_hex(data):
    return _hexlify(_sha256(data))


def _join(a, b):
    if not a:
        return b
    if a.endswith("/"):
        return a + b
    return a + "/" + b


def _exists(path):
    try:
        os.stat(path)
        return True
    except OSError:
        return False


def _is_dir(path):
    try:
        os.listdir(path)
        return True
    except OSError:
        return False


def _ensure_dir(path):
    if not path or path == "/" or _exists(path):
        return
    parent = path.rsplit("/", 1)[0] if "/" in path else ""
    if parent:
        _ensure_dir(parent)
    try:
        os.mkdir(path)
    except OSError:
        if not _exists(path):
            raise


def _rmtree(path):
    if not _exists(path):
        return
    if not _is_dir(path):
        try:
            os.remove(path)
        except OSError:
            pass
        return
    try:
        names = os.listdir(path)
    except OSError:
        names = []
    for name in names:
        _rmtree(_join(path, name))
    try:
        os.rmdir(path)
    except OSError:
        pass


def is_safe_relpath(path):
    if not isinstance(path, str) or not path or len(path) > 128:
        return False
    if path.startswith("/") or "\\" in path or "\x00" in path:
        return False
    if ":" in path:
        return False
    for part in path.split("/"):
        if not part or part in (".", "..") or part.startswith("."):
            return False
    return True


def is_safe_name(name):
    if not isinstance(name, str) or not name or len(name) > 32:
        return False
    if "/" in name or "\\" in name or name.startswith(".") or ".." in name:
        return False
    return True


def _read_tree(root, prefix=""):
    files = {}
    for name in sorted(os.listdir(root)):
        if name in ("app.json", "__pycache__") or name.endswith(".pyc") or name.startswith("."):
            continue
        full = _join(root, name)
        rel = (prefix + "/" + name) if prefix else name
        if _is_dir(full):
            files.update(_read_tree(full, rel))
        else:
            with open(full, "rb") as f:
                files[rel] = f.read()
    return files


def _write_tree(dest, files):
    _ensure_dir(dest)
    for rel in sorted(files.keys()):
        if not is_safe_relpath(rel):
            raise ValueError("unsafe bundle path %r" % (rel,))
        full = _join(dest, rel)
        parent = full.rsplit("/", 1)[0]
        if parent:
            _ensure_dir(parent)
        with open(full, "wb") as f:
            f.write(files[rel])


def create_bundle(app_dir, manifest, seed=None, backend=None, sign_fn=None):
    """Create a signed bundle from an app directory and manifest dict."""
    from .supervisor import validate_manifest

    normalized = validate_manifest(manifest)
    files = _read_tree(app_dir)
    if normalized["entry"] not in files:
        raise ValueError("entry %r not found in app directory" % (normalized["entry"],))
    files_meta = {}
    for rel in sorted(files.keys()):
        if not is_safe_relpath(rel):
            raise ValueError("unsafe app file path %r" % (rel,))
        files_meta[rel] = {"size": len(files[rel]), "sha256": _sha256_hex(files[rel])}
    manifest_out = dict(normalized)
    manifest_out["files"] = files_meta
    manifest_bytes = json.dumps(manifest_out).encode("utf-8")
    if len(manifest_bytes) > MAX_MANIFEST_SIZE:
        raise ValueError("manifest too large")
    payload = b"".join(files[rel] for rel in sorted(files.keys()))
    if len(payload) > MAX_PAYLOAD_SIZE:
        raise ValueError("app payload too large")
    body = (
        BUNDLE_MAGIC
        + struct.pack("<H", len(manifest_bytes))
        + manifest_bytes
        + struct.pack("<I", len(payload))
        + payload
    )
    if sign_fn is not None:
        sig = bytes(sign_fn(body))
    elif seed is not None:
        sig = bytes(backend.ed25519_sign(seed, body) if backend is not None else _ed25519_sign(seed, body))
    else:
        sig = ZERO_SIG
    if len(sig) != SIGNATURE_SIZE:
        raise ValueError("signature must be 64 bytes")
    return body + sig


def parse_bundle(data):
    """Parse and structurally validate a bundle (without checking signature)."""
    data = bytes(data)
    if len(data) < 4 + 2 + 4 + SIGNATURE_SIZE:
        raise ValueError("bundle too short")
    if data[:4] != BUNDLE_MAGIC:
        raise ValueError("bad bundle magic")
    mlen = struct.unpack_from("<H", data, 4)[0]
    if mlen == 0 or mlen > MAX_MANIFEST_SIZE:
        raise ValueError("invalid manifest length")
    mstart = 6
    mend = mstart + mlen
    if mend + 4 + SIGNATURE_SIZE > len(data):
        raise ValueError("truncated bundle manifest")
    try:
        manifest = json.loads(data[mstart:mend].decode("utf-8"))
    except Exception as exc:
        raise ValueError("invalid bundle manifest: %r" % (exc,))
    if not isinstance(manifest, dict):
        raise ValueError("bundle manifest must be an object")
    plen = struct.unpack_from("<I", data, mend)[0]
    pstart = mend + 4
    pend = pstart + plen
    if pend + SIGNATURE_SIZE != len(data):
        raise ValueError("bundle payload length mismatch")
    if plen > MAX_PAYLOAD_SIZE:
        raise ValueError("bundle payload too large")
    files_meta = manifest.get("files")
    if not isinstance(files_meta, dict) or not files_meta:
        raise ValueError("manifest missing files map")
    payload = data[pstart:pend]
    files = {}
    pos = 0
    for rel in sorted(files_meta.keys()):
        if not is_safe_relpath(rel):
            raise ValueError("unsafe bundle path %r" % (rel,))
        meta = files_meta[rel]
        if not isinstance(meta, dict):
            raise ValueError("invalid file metadata for %r" % (rel,))
        size = meta.get("size")
        digest = meta.get("sha256")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise ValueError("invalid file size for %r" % (rel,))
        if not isinstance(digest, str) or len(digest) != 64:
            raise ValueError("invalid file digest for %r" % (rel,))
        if pos + size > len(payload):
            raise ValueError("payload truncated at %r" % (rel,))
        chunk = payload[pos : pos + size]
        pos += size
        if _sha256_hex(chunk) != digest.lower():
            raise ValueError("digest mismatch for %r" % (rel,))
        files[rel] = chunk
    if pos != len(payload):
        raise ValueError("payload has trailing bytes")
    signature = data[pend : pend + SIGNATURE_SIZE]
    body = data[:pend]
    return {"manifest": manifest, "files": files, "signature": signature, "body": body}


def _normalize_signers(signers):
    out = []
    for signer in signers or ():
        if isinstance(signer, str):
            try:
                signer = bytes.fromhex(signer)
            except Exception:
                raise ValueError("invalid signer hex key")
        signer = bytes(signer)
        if len(signer) != 32:
            raise ValueError("signer pubkey must be 32 bytes")
        out.append(signer)
    return out


def verify_bundle(data, allowed_signers=None, allow_unsigned=False):
    """Verify signature + integrity and return manifest, files and signer."""
    parsed = parse_bundle(data)
    sig = parsed["signature"]
    body = parsed["body"]
    if sig == ZERO_SIG:
        if not allow_unsigned:
            raise ValueError("unsigned bundle rejected")
        signer = None
        unsigned = True
    else:
        signer = None
        for pub in _normalize_signers(allowed_signers):
            if _ed25519_verify(pub, body, sig):
                signer = pub
                break
        if signer is None:
            raise ValueError("bundle signature not from a trusted signer")
        unsigned = False
    return {
        "manifest": parsed["manifest"],
        "files": parsed["files"],
        "signer": signer,
        "unsigned": unsigned,
    }


def install_bundle(
    runtime,
    apps_dir,
    data,
    allowed_signers=None,
    allow_unsigned=False,
    supervisor=None,
):
    """Verify, stage, and atomically install a bundle into apps_dir/<name>."""
    from .supervisor import validate_manifest

    verified = verify_bundle(data, allowed_signers, allow_unsigned=allow_unsigned)
    manifest = validate_manifest(verified["manifest"])
    name = manifest["name"]
    if not is_safe_name(name):
        raise ValueError("unsafe app name %r" % (name,))
    files = verified["files"]
    if manifest["entry"] not in files:
        raise ValueError("bundle entry %r missing from files" % (manifest["entry"],))
    _ensure_dir(apps_dir)
    app_dir = _join(apps_dir, name)
    staging = _join(apps_dir, "." + name + ".staging")
    prev = _join(apps_dir, "." + name + ".prev")
    _rmtree(staging)
    try:
        _write_tree(staging, files)
        with open(_join(staging, "app.json"), "w") as f:
            f.write(json.dumps(manifest))
        _rmtree(prev)
        had_old = _exists(app_dir)
        if had_old:
            os.rename(app_dir, prev)
        try:
            os.rename(staging, app_dir)
        except Exception:
            if had_old and _exists(prev) and not _exists(app_dir):
                try:
                    os.rename(prev, app_dir)
                except Exception:
                    pass
            raise
    except Exception:
        _rmtree(staging)
        raise
    result = {
        "name": name,
        "version": manifest["version"],
        "signer": verified["signer"],
        "unsigned": verified["unsigned"],
        "status": "installed",
    }
    if supervisor is not None:
        reload_result = supervisor.refresh_app(name)
        if isinstance(reload_result, str) and reload_result.startswith("error:"):
            result["status"] = "installed_load_failed"
            result["error"] = reload_result
        else:
            result["status"] = "loaded"
    return result


def rollback_app(apps_dir, name):
    """Restore the previous version of an app from .<name>.prev."""
    if not is_safe_name(name):
        raise ValueError("unsafe app name %r" % (name,))
    app_dir = _join(apps_dir, name)
    prev = _join(apps_dir, "." + name + ".prev")
    bad = _join(apps_dir, "." + name + ".bad")
    if not _exists(prev):
        raise ValueError("no previous version for %r" % (name,))
    _rmtree(bad)
    had_current = _exists(app_dir)
    if had_current:
        os.rename(app_dir, bad)
    try:
        os.rename(prev, app_dir)
    except Exception:
        if had_current and _exists(bad) and not _exists(app_dir):
            try:
                os.rename(bad, app_dir)
            except Exception:
                pass
        raise
    _rmtree(bad)
    return True


def has_rollback(apps_dir, name):
    return is_safe_name(name) and _exists(_join(apps_dir, "." + name + ".prev"))
