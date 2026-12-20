"""Folder scanning service with strict containment, streaming SHA-256, and no pre-confirmation parsing."""

from datetime import datetime, timezone
import os
from pathlib import Path
from typing import Any, Dict, List
import uuid

from app.evidence.classifier import classify_evidence
from app.evidence.config import MAX_UPLOAD_SIZE_BYTES, SCAN_HEADER_SAMPLE_BYTES
from app.evidence.file_identifier import compute_sha256_file_stream, identify_file_from_path
from app.evidence.repositories_shim import resolve_case_target_folder
from app.evidence.repository import EvidenceWorkflowRepository


class FolderAccessError(Exception):
    """Raised when a scan path is invalid, missing, or escapes the assigned folder."""

    def __init__(self, status_code: int, error_code: str, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.error_code = error_code
        self.detail = detail


def resolve_and_validate_case_folder(
    case_id: str, requested_folder: str, repo: EvidenceWorkflowRepository
) -> tuple[Path, Path]:
    """Validate that `requested_folder` stays strictly inside the case's assigned root."""
    return resolve_case_target_folder(case_id, requested_folder, repo, FolderAccessError)


def scan_case_folder(
    case_id: str,
    requested_folder: str,
    repo: EvidenceWorkflowRepository,
) -> Dict[str, Any]:
    """Recursively scan an assigned case folder using streaming SHA-256 without parsing records.

    Guarantees:
    - Original files are opened strictly read-only.
    - Genuine streaming SHA-256 digests are computed even for files exceeding MAX_UPLOAD_SIZE_BYTES.
    - File-size limits are enforced independently (oversized files marked `scan_status="unsupported"`).
    - Symlinks escaping the assigned root are skipped.
    """
    assigned_root, target_dir = resolve_and_validate_case_folder(case_id, requested_folder, repo)
    scan_id = f"scan-{uuid.uuid4().hex[:16]}"
    scan_ts = datetime.now(timezone.utc).isoformat()

    existing_items = repo.list_inventory_items(case_id)
    sha_to_first_file_id: Dict[str, str] = {}
    existing_by_rel_sha: Dict[tuple[str, str], Dict[str, Any]] = {}
    for it in existing_items:
        sha = it.get("file_hash_sha256")
        if sha and sha not in sha_to_first_file_id:
            sha_to_first_file_id[sha] = it["file_id"]
        rel_key = it.get("relative_path") or it.get("source_path")
        existing_by_rel_sha[(rel_key, sha)] = it

    discovered_paths: List[Path] = []
    for root, dirs, files in os.walk(target_dir, followlinks=False):
        dirs.sort()
        # Prevent walking directory symlinks/junctions that escape assigned_root
        safe_dirs = []
        for dname in dirs:
            dpath = Path(root) / dname
            if dpath.is_symlink():
                try:
                    if not dpath.resolve().is_relative_to(assigned_root):
                        continue
                except OSError:
                    continue
            safe_dirs.append(dname)
        dirs[:] = safe_dirs

        for fname in sorted(files):
            fpath = Path(root) / fname
            if fpath.is_symlink():
                try:
                    if not fpath.resolve().is_relative_to(assigned_root):
                        continue
                except OSError:
                    continue
            discovered_paths.append(fpath)

    scanned_items: List[Dict[str, Any]] = []
    ready_count = 0
    unsupported_count = 0
    corrupted_count = 0
    duplicate_count = 0

    for fpath in discovered_paths:
        resolved_file = fpath.resolve()
        if not resolved_file.is_relative_to(assigned_root):
            continue
        rel_path = resolved_file.relative_to(assigned_root).as_posix()
        ext = resolved_file.suffix.lower()
        size_bytes = resolved_file.stat().st_size

        # Always compute real streaming SHA-256 (never a placeholder!)
        file_sha = compute_sha256_file_stream(resolved_file)
        notes: List[str] = []

        if size_bytes > MAX_UPLOAD_SIZE_BYTES:
            ident = identify_file_from_path(
                resolved_file,
                sha256=file_sha,
                header_sample_bytes=SCAN_HEADER_SAMPLE_BYTES,
            )
            detected_format = ident.detected_format
            evidence_category = "unknown"
            scan_status = "unsupported"
            if ident.note:
                notes.append(ident.note)
            notes.append(
                f"File size ({size_bytes} bytes) exceeds processing limit of {MAX_UPLOAD_SIZE_BYTES} bytes"
            )
        else:
            ident = identify_file_from_path(
                resolved_file,
                sha256=file_sha,
                header_sample_bytes=max(size_bytes, 1),
            )
            detected_format = ident.detected_format
            if ident.note:
                notes.append(ident.note)

            if ident.is_corrupted:
                evidence_category = (
                    detected_format
                    if detected_format in ("docx", "xlsx")
                    else ("general_pdf" if detected_format == "pdf" else "unknown")
                )
                scan_status = "corrupted"
            elif not ident.is_supported:
                evidence_category = "unknown"
                scan_status = "unsupported"
            else:
                # Lightweight header/page-1 classification ONLY (no record parsing before confirmation)
                if ident.detected_format in ("csv", "txt", "pdf"):
                    with resolved_file.open("rb") as handle:
                        data = handle.read(
                            size_bytes if ident.detected_format == "pdf" else min(size_bytes, 131072)
                        )
                else:
                    data = b""
                cls = classify_evidence(ident.detected_format, data, is_corrupted=False)
                evidence_category = cls.evidence_category
                notes.extend(cls.warnings)
                if (
                    ident.detected_format == "pdf"
                    and cls.confidence == "uncertain"
                    and any(
                        "invalid or unreadable" in w.lower() or "0 pages" in w.lower()
                        for w in cls.warnings
                    )
                ):
                    scan_status = "corrupted"
                elif evidence_category in ("unknown", "ambiguous"):
                    scan_status = "unsupported"
                else:
                    scan_status = "ready"

        prior_same = existing_by_rel_sha.get((rel_path, file_sha))
        file_id = prior_same["file_id"] if prior_same else str(uuid.uuid4())
        import_status = prior_same["import_status"] if prior_same else "pending_confirmation"
        evidence_id = prior_same.get("evidence_id") if prior_same else None

        if file_sha in sha_to_first_file_id and sha_to_first_file_id[file_sha] != file_id:
            duplicate_status = "duplicate"
            duplicate_of = sha_to_first_file_id[file_sha]
            duplicate_count += 1
        else:
            duplicate_status = "unique"
            duplicate_of = None
            if file_sha not in sha_to_first_file_id:
                sha_to_first_file_id[file_sha] = file_id

        if scan_status == "ready":
            ready_count += 1
        elif scan_status == "corrupted":
            corrupted_count += 1
        else:
            unsupported_count += 1

        scanned_items.append(
            {
                "file_id": file_id,
                "scan_id": scan_id,
                "case_id": case_id,
                "filename": resolved_file.name,
                "relative_path": rel_path,
                "source_path": str(resolved_file),
                "extension": ext,
                "file_size_bytes": size_bytes,
                "detected_format": detected_format,
                "evidence_category": evidence_category,
                "file_hash_sha256": file_sha,
                "scan_status": scan_status,
                "duplicate_status": duplicate_status,
                "duplicate_of": duplicate_of,
                "import_status": import_status,
                "evidence_id": evidence_id,
                "scan_notes": list(dict.fromkeys(notes)),
                "scanned_at": scan_ts,
            }
        )

    if scanned_items:
        repo.save_inventory_items(case_id, scanned_items)

    return {
        "scan_id": scan_id,
        "case_id": case_id,
        "scanned_folder": str(target_dir),
        "scan_timestamp": scan_ts,
        "total_files_found": len(scanned_items),
        "ready_count": ready_count,
        "unsupported_count": unsupported_count,
        "corrupted_count": corrupted_count,
        "duplicate_count": duplicate_count,
        "items": scanned_items,
    }
