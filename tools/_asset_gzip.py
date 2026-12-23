"""Deterministic gzip helper shared by build tooling."""

import gzip


def compress(data):
    """Compress bytes with deterministic output for reproducible bundles."""
    return gzip.compress(bytes(data), compresslevel=9, mtime=0)
