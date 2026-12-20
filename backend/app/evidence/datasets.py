"""Read-only dataset locator driven by the MODULE2_DATASETS_DIR environment variable.

All raw and synthetic datasets remain untouched and read-only in their external location.
"""

import os
from pathlib import Path
from typing import Optional


def get_datasets_dir() -> Optional[Path]:
    """Return the resolved read-only datasets root if MODULE2_DATASETS_DIR is set and exists."""
    raw = os.environ.get("MODULE2_DATASETS_DIR", "").strip()
    if not raw:
        return None
    candidate = Path(raw).resolve(strict=False)
    if candidate.exists() and candidate.is_dir():
        return candidate
    return None


def get_raw_datasets_dir() -> Optional[Path]:
    """Return `<MODULE2_DATASETS_DIR>/raw` when available."""
    root = get_datasets_dir()
    if root is None:
        return None
    candidate = root / "raw"
    return candidate if candidate.exists() and candidate.is_dir() else None


def get_synthetic_datasets_dir() -> Optional[Path]:
    """Return `<MODULE2_DATASETS_DIR>/synthetic` when available."""
    root = get_datasets_dir()
    if root is None:
        return None
    candidate = root / "synthetic"
    return candidate if candidate.exists() and candidate.is_dir() else None
