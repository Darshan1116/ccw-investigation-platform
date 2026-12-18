"""Read-only streaming SHA-256 hashing utilities for evidence integrity."""

import hashlib
from pathlib import Path

from app.core.errors import PathNotAllowedError

_CHUNK_SIZE = 65536  # 64 KiB streaming read buffer


def sha256_bytes(data: bytes) -> str:
    """Compute the lowercase hex SHA-256 digest of an in-memory bytes buffer."""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str | Path) -> str:
    """Stream-compute the lowercase hex SHA-256 digest of a file in read-only mode.

    Never opens the target file in write or append mode, preserving evidence
    timestamps and byte-for-byte integrity.
    """
    target = Path(path)
    if not target.exists() or not target.is_file():
        raise PathNotAllowedError("Target path does not exist or is not a regular file.")

    digest = hashlib.sha256()
    with target.open("rb") as handle:
        while chunk := handle.read(_CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()
