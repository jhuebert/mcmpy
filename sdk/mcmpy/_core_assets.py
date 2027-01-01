"""Frozen or on-disk static assets for core web pages (manager and launcher)."""

from . import http
from . import storage as _storage

_join = _storage._join
_ASSET_FILES = (
    ("index", "index.html"),
    ("css", "style.css"),
    ("js", "app.js"),
    ("favicon", "favicon.svg"),
)
_STATIC_PATHS = {
    "/": ("index", "text/html; charset=utf-8"),
    "/index.html": ("index", "text/html; charset=utf-8"),
    "/style.css": ("css", "text/css"),
    "/app.js": ("js", "application/javascript"),
    "/favicon.svg": ("favicon", "image/svg+xml"),
    "/favicon.ico": ("favicon", "image/svg+xml"),
}


def _repo_root(module_file):
    here = str(module_file or "")
    base = here.rsplit("/", 1)[0] if "/" in here else ""
    for _ in range(2):
        if not base:
            break
        base = base.rsplit("/", 1)[0] if "/" in base else ""
    return base


def _load_raw(module_name, directory, module_file):
    raw = None
    try:
        module = __import__("mcmpy." + module_name, None, None, ["INDEX"])
        raw = {
            "index": (module.INDEX, "gzip"),
            "css": (module.CSS, "gzip"),
            "js": (module.JS, "gzip"),
            "favicon": (module.FAVICON, None),
        }
    except Exception:
        raw = None
    if raw is not None:
        return raw
    try:
        root = _repo_root(module_file)
        page_dir = (root.rstrip("/") + "/" + directory) if root else directory
        out = {}
        for key, filename in _ASSET_FILES:
            out[key] = (_storage.read_file(_join(page_dir, filename)), None)
        return out
    except Exception:
        return None


class CorePage:
    """Serve one built-in page's static assets with gzip and ETag support."""

    def __init__(self, assets, missing_html, missing_message):
        self.assets = assets
        self.missing_html = missing_html
        self.missing_message = missing_message

    def response(self, method, path, headers=None):
        if method not in ("GET", "HEAD"):
            return None
        spec = _STATIC_PATHS.get(path)
        if spec is None:
            return None
        key, ctype = spec
        if not self.assets:
            if key == "index":
                return 200, ctype, b"" if method == "HEAD" else self.missing_html
            return 404, "text/plain", self.missing_message
        payload, encoding, etag = self.assets[key]
        base_headers = http.static_headers(etag)
        if http.etag_matches(headers, etag):
            return 304, ctype, b"", base_headers
        return (
            200,
            ctype,
            b"" if method == "HEAD" else payload,
            http.static_headers(etag, encoding),
        )


def page_assets(module_name, directory, module_file, missing_html, missing_message):
    raw = _load_raw(module_name, directory, module_file)
    assets = None
    if raw is not None:
        assets = {}
        for key, item in raw.items():
            payload, encoding = item
            if not isinstance(payload, (bytes, bytearray)):
                payload = str(payload).encode()
            payload = bytes(payload)
            assets[key] = (payload, encoding, http.etag_bytes(payload))
    return CorePage(assets, missing_html, missing_message)
