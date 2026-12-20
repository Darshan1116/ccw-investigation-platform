"""Import confirmation validation, retry/recovery, and isolated background worker execution."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional
from uuid import UUID
import uuid

from fastapi import BackgroundTasks

from app.evidence.config import MAX_UPLOAD_SIZE_BYTES
from app.evidence.persistence_adapter import adapt_parse_result
from app.evidence.pipeline import RejectedUploadError, process_evidence_upload
from app.evidence.repository import EvidenceWorkflowRepository, PostgresEvidenceRepository
from app.evidence.schemas import ConfirmImportRequest

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


class ImportValidationError(Exception):
    """Raised when confirm-import or retry fails pre-execution validation."""

    def __init__(self, status_code: int, error_code: str, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.error_code = error_code
        self.detail = detail


def _derive_idempotency_key(case_id: str, selected_ids: List[str], provided: Optional[str]) -> str:
    if provided and provided.strip():
        return provided.strip()
    payload = json.dumps({"case_id": case_id, "files": sorted(selected_ids)}, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:40]


def _compute_row_counts(full_result: Dict[str, Any]) -> tuple[int, int, int]:
    edata = full_result.get("extracted_data") or {}
    status = full_result.get("processing_status")
    total = int(full_result.get("extracted_record_count") or 0)

    if isinstance(edata, dict) and "valid_record_count" in edata and "invalid_record_count" in edata:
        valid = int(edata["valid_record_count"])
        invalid = int(edata["invalid_record_count"])
        return total, valid, invalid

    if status in ("success", "partial"):
        return total, total, 0
    return total, 0, total


def confirm_and_queue_import(
    req: ConfirmImportRequest,
    background_tasks: BackgroundTasks,
    repo: EvidenceWorkflowRepository,
    *,
    confirmed_by_user_id: Optional[UUID] = None,
    confirmed_by_label: Optional[str] = None,
    session_factory: Optional[Callable[[], Session]] = None,
) -> Dict[str, Any]:
    """Validate confirmation, case ownership, and file readiness; then queue an import job.

    Reuses existing job if the same `(case_id, idempotency_key)` was already queued/completed.
    """
    case_id_str = str(req.case_id)
    if not req.confirmation.confirmed:
        raise ImportValidationError(
            400,
            "CONFIRMATION_REQUIRED",
            "Explicit officer confirmation (confirmation.confirmed=true) is required before importing or parsing evidence.",
        )

    selected_ids = list(dict.fromkeys(req.selected_file_ids))
    if not selected_ids:
        raise ImportValidationError(400, "NO_FILES_SELECTED", "At least one file_id must be selected for import.")

    idem_key = _derive_idempotency_key(case_id_str, selected_ids, req.idempotency_key)
    if isinstance(repo, PostgresEvidenceRepository) and req.idempotency_key:
        existing_job = repo.find_import_job_by_idempotency_key(req.case_id, idem_key)
        if existing_job is not None:
            return {
                "job_id": existing_job["job_id"],
                "external_ref": existing_job.get("external_ref"),
                "case_id": existing_job["case_id"],
                "status": existing_job["status"],
                "selected_file_ids": existing_job["selected_file_ids"],
                "confirmed_by": existing_job["confirmed_by"],
                "created_at": existing_job["created_at"],
                "reused_existing_job": True,
            }

    assigned_root = repo.get_case_assigned_root(case_id_str)
    validated_items: List[Dict[str, Any]] = []

    for fid in selected_ids:
        item = repo.get_inventory_item(fid)
        if item is None:
            raise ImportValidationError(404, "FILE_NOT_FOUND", f"Inventory file '{fid}' does not exist.")
        if item.get("case_id") != case_id_str:
            raise ImportValidationError(
                403,
                "CASE_ID_MISMATCH",
                f"File '{fid}' belongs to case '{item.get('case_id')}', not '{case_id_str}'.",
            )
        if item.get("scan_status") != "ready":
            raise ImportValidationError(
                422,
                "UNSUPPORTED_OR_CORRUPTED_FILE",
                f"File '{fid}' ({item.get('filename')}) has scan_status='{item.get('scan_status')}' and cannot be imported.",
            )

        src_path = Path(item["source_path"]).resolve()
        if assigned_root is None or not src_path.is_relative_to(assigned_root.resolve()):
            raise ImportValidationError(
                403,
                "PATH_ACCESS_DENIED",
                f"File '{fid}' resolves outside the assigned folder for case '{case_id_str}'.",
            )
        if not src_path.exists() or not src_path.is_file():
            repo.update_inventory_item(fid, {"import_status": "unavailable"})
            raise ImportValidationError(
                400,
                "FILE_UNAVAILABLE",
                f"File '{fid}' ({item.get('filename')}) is no longer available on disk.",
            )
        if src_path.stat().st_size > MAX_UPLOAD_SIZE_BYTES:
            raise ImportValidationError(
                413,
                "FILE_TOO_LARGE",
                f"File '{fid}' exceeds maximum processing size of {MAX_UPLOAD_SIZE_BYTES} bytes.",
            )
        validated_items.append(item)

    resolved_actor_label = (
        (req.confirmation.confirmed_by or "").strip()
        or (confirmed_by_label or "").strip()
        or "officer"
    )
    job_id = str(uuid.uuid4())
    created_at = datetime.now(timezone.utc).isoformat()

    job_record: Dict[str, Any] = {
        "job_id": job_id,
        "case_id": case_id_str,
        "confirmed_by_user_id": str(confirmed_by_user_id) if confirmed_by_user_id else None,
        "confirmed_by": resolved_actor_label,
        "confirmation_notes": req.confirmation.notes,
        "idempotency_key": req.idempotency_key,
        "column_mapping": req.column_mapping,
        "status": "queued",
        "selected_file_ids": [it["file_id"] for it in validated_items],
        "files_processed": 0,
        "files_pending": len(validated_items),
        "rows_read": 0,
        "rows_accepted": 0,
        "rows_rejected": 0,
        "retry_count": 0,
        "errors": [],
        "warnings": [],
        "file_results": [],
        "created_at": created_at,
        "started_at": None,
        "completed_at": None,
        "heartbeat_at": None,
    }
    repo.create_import_job(job_record)

    for it in validated_items:
        repo.update_inventory_item(it["file_id"], {"import_status": "queued"})

    if isinstance(repo, PostgresEvidenceRepository):
        background_tasks.add_task(
            execute_import_job_in_new_session,
            job_record["job_id"],
            session_factory=session_factory,
        )
    else:
        background_tasks.add_task(execute_import_job, job_record["job_id"], repo)

    return {
        "job_id": job_record["job_id"],
        "external_ref": job_record.get("external_ref"),
        "case_id": case_id_str,
        "status": "queued",
        "selected_file_ids": job_record["selected_file_ids"],
        "confirmed_by": resolved_actor_label,
        "created_at": created_at,
        "reused_existing_job": False,
    }


def execute_import_job_in_new_session(
    job_id: str,
    *,
    session_factory: Optional[Callable[[], Session]] = None,
) -> None:
    """Background worker wrapper that ALWAYS owns its own `SessionLocal()` session."""
    if session_factory is None:
        from app.core.db import SessionLocal

        factory: Callable[[], Session] = SessionLocal
    else:
        factory = session_factory

    db = factory()
    try:
        repo = PostgresEvidenceRepository(db)
        execute_import_job(job_id, repo)
    finally:
        db.close()


def execute_import_job(
    job_id: str,
    repo: EvidenceWorkflowRepository,
    *,
    persist_json_standalone: Optional[bool] = None,
) -> None:
    """Process all confirmed files through Module 2 pipeline.

    - In PostgreSQL mode:
      - References original read-only folder source files without copying (`save_original=False`).
      - Persists one primary `EvidenceRecord` per `(case_id, file_hash_sha256, parser_version)`.
      - Inserts normalized & rejected rows idempotently (`ON CONFLICT DO NOTHING`).
      - Logs summary audit events via `app.audit.service.log_event`.
    - In standalone JSON mode:
      - Preserves standalone JSON result storage behavior verbatim.
    """
    is_pg = isinstance(repo, PostgresEvidenceRepository)
    use_json = (not is_pg) if persist_json_standalone is None else persist_json_standalone

    job = repo.get_import_job(job_id)
    if job is None:
        return

    now_iso = datetime.now(timezone.utc).isoformat()
    repo.update_import_job(
        job_id,
        {"status": "running", "started_at": now_iso, "heartbeat_at": now_iso},
    )

    selected_ids: List[str] = list(job["selected_file_ids"])
    files_processed = 0
    files_pending = len(selected_ids)
    total_read = 0
    total_accepted = 0
    total_rejected = 0
    job_errors: List[str] = []
    job_warnings: List[str] = []
    file_results: List[Dict[str, Any]] = []
    failed_files = 0
    column_mapping = job.get("column_mapping")

    for fid in selected_ids:
        item = repo.get_inventory_item(fid)
        if item is None:
            failed_files += 1
            files_processed += 1
            files_pending -= 1
            err = f"{fid}: inventory item missing during job execution"
            job_errors.append(err)
            file_results.append(
                {
                    "file_id": fid,
                    "filename": "unknown",
                    "import_status": "failed",
                    "errors": [err],
                }
            )
            continue

        src_path = Path(item["source_path"])
        try:
            if not src_path.exists() or not src_path.is_file():
                raise OSError(f"Source file no longer exists on disk: {src_path}")

            raw_bytes = src_path.read_bytes()
            metadata, full_result = process_evidence_upload(
                item["filename"],
                raw_bytes,
                column_mapping=column_mapping,
                save_original=(not is_pg),  # folder imports reference read-only source in place
                persist_json=use_json,
            )

            reused_existing = False
            ev_id_out = metadata["evidence_id"]
            if is_pg:
                adapted = adapt_parse_result(
                    parser_name=metadata["parser_name"],
                    evidence_category=metadata["evidence_category"],
                    source_file=item.get("relative_path") or item["filename"],
                    source_sha256=metadata["file_hash_sha256"],
                    processing_status=metadata["processing_status"],
                    extracted_data=full_result.get("extracted_data"),
                    errors=metadata.get("errors"),
                )
                ev_record, reused_existing = repo.upsert_evidence_with_records(
                    case_id=UUID(str(job["case_id"])),
                    uploaded_by=UUID(str(job["confirmed_by_user_id"])),
                    source_type="folder_import",
                    metadata=metadata,
                    adapted=adapted,
                    import_job_id=UUID(str(job["job_id"])),
                    source_relative_path=item.get("relative_path"),
                    source_path=str(src_path),
                    column_mapping=column_mapping,
                )
                ev_id_out = str(ev_record.id)
                r_read, r_acc, r_rej = adapted.rows_read, adapted.rows_accepted, adapted.rows_rejected
            else:
                r_read, r_acc, r_rej = _compute_row_counts(full_result)

            p_status = metadata["processing_status"]
            imp_status = "imported" if p_status in ("success", "partial") else "failed"
            if imp_status == "failed":
                failed_files += 1

            repo.update_inventory_item(
                fid,
                {
                    "import_status": imp_status,
                    "evidence_id": ev_id_out,
                },
            )

            f_warns = list(metadata.get("warnings") or [])
            f_errs = list(metadata.get("errors") or [])
            if reused_existing:
                f_warns.append("Reused existing primary evidence record for identical case/SHA-256/parser_version.")
            job_warnings.extend([f"{item['filename']}: {w}" for w in f_warns])
            job_errors.extend([f"{item['filename']}: {e}" for e in f_errs])

            total_read += r_read
            total_accepted += r_acc
            total_rejected += r_rej
            file_results.append(
                {
                    "file_id": fid,
                    "filename": item["filename"],
                    "import_status": imp_status,
                    "evidence_id": ev_id_out,
                    "reused_existing": reused_existing,
                    "rows_read": r_read,
                    "rows_accepted": r_acc,
                    "rows_rejected": r_rej,
                    "warnings": f_warns,
                    "errors": f_errs,
                }
            )
        except (RejectedUploadError, OSError, Exception) as exc:
            failed_files += 1
            err_msg = getattr(exc, "detail", str(exc))
            repo.update_inventory_item(fid, {"import_status": "failed"})
            job_errors.append(f"{item['filename']}: {err_msg}")
            file_results.append(
                {
                    "file_id": fid,
                    "filename": item["filename"],
                    "import_status": "failed",
                    "errors": [err_msg],
                }
            )

        files_processed += 1
        files_pending -= 1
        repo.update_import_job(
            job_id,
            {
                "files_processed": files_processed,
                "files_pending": files_pending,
                "rows_read": total_read,
                "rows_accepted": total_accepted,
                "rows_rejected": total_rejected,
                "errors": job_errors,
                "warnings": job_warnings,
                "file_results": file_results,
                "heartbeat_at": datetime.now(timezone.utc).isoformat(),
            },
        )

    if failed_files == len(selected_ids) and len(selected_ids) > 0:
        final_status = "failed"
    elif failed_files > 0 or job_errors:
        final_status = "completed_with_errors"
    else:
        final_status = "completed"

    completed_at = datetime.now(timezone.utc).isoformat()
    repo.update_import_job(
        job_id,
        {
            "status": final_status,
            "completed_at": completed_at,
            "heartbeat_at": completed_at,
        },
    )

    if is_pg:
        from app.audit.service import log_event

        log_event(
            repo.db,
            user_id=UUID(str(job["confirmed_by_user_id"])),
            case_id=UUID(str(job["case_id"])),
            event_type="EVIDENCE_IMPORT_COMPLETED" if final_status != "failed" else "EVIDENCE_IMPORT_FAILED",
            details={
                "job_id": str(job["job_id"]),
                "status": final_status,
                "files_processed": files_processed,
                "failed_files": failed_files,
                "rows_read": total_read,
                "rows_accepted": total_accepted,
                "rows_rejected": total_rejected,
            },
            source_reference=f"import-job:{job['job_id']}",
            commit=True,
        )


def prepare_job_retry(
    job_id: str,
    repo: EvidenceWorkflowRepository,
    background_tasks: BackgroundTasks,
    *,
    session_factory: Optional[Callable[[], Session]] = None,
) -> Dict[str, Any]:
    """Safely re-queue a `failed` or `completed_with_errors` import job without duplicating records."""
    job = repo.get_import_job(job_id)
    if job is None:
        raise ImportValidationError(404, "JOB_NOT_FOUND", f"No import job found for '{job_id}'.")
    if job["status"] not in ("failed", "completed_with_errors"):
        raise ImportValidationError(
            422,
            "JOB_NOT_RETRYABLE",
            f"Only 'failed' or 'completed_with_errors' jobs can be retried (current status: '{job['status']}').",
        )

    retry_count = int(job.get("retry_count", 0)) + 1
    updated = repo.update_import_job(
        job_id,
        {
            "status": "queued",
            "retry_count": retry_count,
            "files_processed": 0,
            "files_pending": len(job["selected_file_ids"]),
            "completed_at": None,
            "heartbeat_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    if isinstance(repo, PostgresEvidenceRepository):
        background_tasks.add_task(
            execute_import_job_in_new_session,
            job_id,
            session_factory=session_factory,
        )
    else:
        background_tasks.add_task(execute_import_job, job_id, repo)
    assert updated is not None
    return updated
