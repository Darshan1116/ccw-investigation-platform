"""Standalone JSON evidence storage, SHA-256 duplicate tracking, and traceability logging.

Preserved for standalone compatibility alongside PostgreSQL persistence.
"""

import json
from pathlib import Path
import re
from typing import Any, Dict, Optional

from app.evidence import config as ev_config


def _safe_filename(filename: str) -> str:
    base = Path(filename).name
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", base)
    return cleaned or "evidence.bin"


def find_existing_by_sha256(sha256: str) -> Optional[str]:
    """Scan persisted metadata records to detect if an identical SHA-256 already exists."""
    ev_config.ensure_storage_dirs()
    for meta_file in ev_config.RESULTS_DIR.glob("*.meta.json"):
        try:
            with open(meta_file, "r", encoding="utf-8") as handle:
                meta = json.load(handle)
            if meta.get("file_hash_sha256") == sha256:
                return meta.get("evidence_id")
        except Exception:
            continue
    return None


def save_original_file(evidence_id: str, original_filename: str, data: bytes) -> Path:
    """Persist untouched original uploaded evidence bytes separately from parsed results."""
    ev_config.ensure_storage_dirs()
    ev_dir = ev_config.ORIGINALS_DIR / evidence_id
    ev_dir.mkdir(parents=True, exist_ok=True)
    target = ev_dir / _safe_filename(original_filename)
    with open(target, "wb") as handle:
        handle.write(data)
    return target


def save_metadata_and_result(
    evidence_id: str, metadata: Dict[str, Any], result_payload: Dict[str, Any]
) -> None:
    """Persist metadata summary and full extracted result JSON."""
    ev_config.ensure_storage_dirs()
    meta_path = ev_config.RESULTS_DIR / f"{evidence_id}.meta.json"
    res_path = ev_config.RESULTS_DIR / f"{evidence_id}.result.json"
    with open(meta_path, "w", encoding="utf-8") as handle:
        json.dump(metadata, handle, indent=2, ensure_ascii=False)
    with open(res_path, "w", encoding="utf-8") as handle:
        json.dump(result_payload, handle, indent=2, ensure_ascii=False)


def append_processing_log(evidence_id: str, log_entry: Dict[str, Any]) -> None:
    """Write an audit/traceability processing log entry for an evidence item."""
    ev_config.ensure_storage_dirs()
    log_path = ev_config.LOGS_DIR / f"{evidence_id}.log.jsonl"
    with open(log_path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(log_entry, ensure_ascii=False) + "\n")


def load_metadata(evidence_id: str) -> Optional[Dict[str, Any]]:
    meta_path = ev_config.RESULTS_DIR / f"{evidence_id}.meta.json"
    if not meta_path.exists():
        return None
    with open(meta_path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def load_result(evidence_id: str) -> Optional[Dict[str, Any]]:
    res_path = ev_config.RESULTS_DIR / f"{evidence_id}.result.json"
    if not res_path.exists():
        return None
    with open(res_path, "r", encoding="utf-8") as handle:
        return json.load(handle)
