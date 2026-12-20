"""Integrated FastAPI router for Module 2 — Evidence Router, Workflow, Rejection Export & Analytics.

All endpoints return Member 1's standard `ok()` / `AppError` JSON envelope and enforce
RBAC + case-level isolation via `app.shared`.
"""

from datetime import datetime, timezone
import json
from typing import Any, Dict, Literal, Optional
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Query, UploadFile
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from app.cases.models import Case
from app.evidence.analytics import (
    compute_call_bank_match,
    compute_cross_case_links,
    compute_number_profile,
    compute_time_window,
    compute_top_contacts,
)
from app.evidence.column_mapping import resolve_column_mapping, validate_custom_mapping
from app.evidence.config import MAX_UPLOAD_SIZE_BYTES
from app.evidence.folder_scanner import FolderAccessError, scan_case_folder
from app.evidence.import_service import (
    ImportValidationError,
    confirm_and_queue_import,
    prepare_job_retry,
)
from app.evidence.persistence_adapter import (
    adapt_parse_result,
    export_rejected_rows_csv,
    reconstruct_extracted_data,
)
from app.evidence.pipeline import RejectedUploadError, process_evidence_upload
from app.evidence.repository import PostgresEvidenceRepository
from app.evidence.schemas import (
    CallBankMatchRequest,
    CallBankMatchResponse,
    CaseInventoryResponse,
    CaseRecordsResponse,
    ColumnMappingPreviewRequest,
    ColumnMappingPreviewResponse,
    ConfirmImportRequest,
    ConfirmImportResponse,
    CrossCaseLinksResponse,
    EvidenceMetadataResponse,
    EvidenceResultResponse,
    FolderScanRequest,
    FolderScanResponse,
    ImportJobStatusResponse,
    InventoryItemResponse,
    NormalizedRecordOut,
    NumberProfileRequest,
    NumberProfileResponse,
    RejectedRowOut,
    RejectedRowsResponse,
    TimeWindowRequest,
    TimeWindowResponse,
    TopContactsRequest,
    TopContactsResponse,
)
from app.shared import (
    AppError,
    NotFoundError,
    ValidationDomainError,
    get_current_user,
    get_db,
    log_event,
    ok,
    require_case_access,
)
from app.users.models import User

router = APIRouter(tags=["evidence"])


def _verify_case_access(
    db: Session, actor: User, case_id: UUID, permission: Literal["view", "edit"], source_ref: str
) -> Case:
    """Enforce case-level access when `case_id` arrives in the request body or from a DB lookup."""
    from sqlalchemy import select

    from app.cases.models import CaseAccess
    from app.shared import ForbiddenError

    case = db.execute(select(Case).where(Case.id == case_id)).scalar_one_or_none()
    if case is None:
        raise NotFoundError(code="CASE_NOT_FOUND", message="Case not found.")
    if actor.role == "admin" or case.created_by == actor.id:
        return case
    access = db.execute(
        select(CaseAccess).where(
            CaseAccess.case_id == case_id,
            CaseAccess.user_id == actor.id,
        )
    ).scalar_one_or_none()
    allowed = access is not None and (
        (permission == "view" and access.permission in ("view", "edit"))
        or (permission == "edit" and access.permission == "edit")
    )
    if not allowed:
        log_event(
            db,
            user_id=actor.id,
            case_id=case_id,
            event_type="PERMISSION_DENIED",
            details={"required_permission": permission, "source": source_ref},
            source_reference=source_ref,
            commit=True,
        )
        raise ForbiddenError("You do not have permission to access this case.")
    return case


def _parse_column_mapping_json(raw: Optional[str]) -> Optional[Dict[str, Any]]:
    if not raw or not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValidationDomainError(
            code="VALIDATION_ERROR",
            message=f"Invalid JSON in column_mapping: {exc}",
        ) from exc
    if not isinstance(parsed, dict):
        raise ValidationDomainError(
            code="VALIDATION_ERROR",
            message="column_mapping must be a JSON object.",
        )
    return parsed


def _handle_direct_upload(
    *,
    case: Case,
    actor: User,
    db: Session,
    filename: str,
    data: bytes,
    column_mapping: Optional[Dict[str, Any]],
    source_reference: str,
) -> dict:
    if len(data) > MAX_UPLOAD_SIZE_BYTES:
        raise AppError(
            code="FILE_TOO_LARGE",
            message=f"File exceeds maximum allowed size of {MAX_UPLOAD_SIZE_BYTES} bytes.",
            status_code=413,
        )
    try:
        metadata, full_result = process_evidence_upload(
            filename,
            data,
            column_mapping=column_mapping,
            save_original=True,  # direct uploads always preserve immutable originals
            persist_json=False,
        )
    except RejectedUploadError as exc:
        raise AppError(
            code=exc.error_code,
            message=exc.detail,
            status_code=exc.status_code,
            details={"detected_format": exc.detected_format, "filename": filename},
        ) from exc

    adapted = adapt_parse_result(
        parser_name=metadata["parser_name"],
        evidence_category=metadata["evidence_category"],
        source_file=filename,
        source_sha256=metadata["file_hash_sha256"],
        processing_status=metadata["processing_status"],
        extracted_data=full_result.get("extracted_data"),
        errors=metadata.get("errors"),
    )
    repo = PostgresEvidenceRepository(db)
    ev_record, reused = repo.upsert_evidence_with_records(
        case_id=case.id,
        uploaded_by=actor.id,
        source_type="direct_upload",
        metadata=metadata,
        adapted=adapted,
        column_mapping=column_mapping,
    )
    log_event(
        db,
        user_id=actor.id,
        case_id=case.id,
        event_type="EVIDENCE_UPLOADED",
        details={
            "evidence_id": str(ev_record.id),
            "filename": filename,
            "sha256": ev_record.file_hash_sha256,
            "category": ev_record.evidence_category,
            "processing_status": ev_record.processing_status,
            "rows_read": adapted.rows_read,
            "rows_accepted": adapted.rows_accepted,
            "rows_rejected": adapted.rows_rejected,
            "reused_existing": reused,
        },
        source_reference=source_reference,
        commit=True,
    )
    payload = EvidenceMetadataResponse(**repo.evidence_to_dict(ev_record, reused_existing=reused))
    return ok(payload.model_dump())


# ==============================================================================
# Folder Inventory & Import Workflow Routes
# ==============================================================================


@router.post("/api/cases/{case_id}/scan")
def scan_evidence_folder_endpoint(
    payload: FolderScanRequest,
    case: Case = Depends(require_case_access("edit")),
    actor: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Read-only recursive scan of the case's assigned evidence folder (no parsing)."""
    repo = PostgresEvidenceRepository(db)
    try:
        result = scan_case_folder(str(case.id), payload.folder_path, repo)
    except FolderAccessError as exc:
        raise AppError(code=exc.error_code, message=exc.detail, status_code=exc.status_code) from exc

    log_event(
        db,
        user_id=actor.id,
        case_id=case.id,
        event_type="EVIDENCE_FOLDER_SCANNED",
        details={
            "scan_id": result["scan_id"],
            "scanned_folder": result["scanned_folder"],
            "total_files_found": result["total_files_found"],
            "ready_count": result["ready_count"],
            "unsupported_count": result["unsupported_count"],
            "corrupted_count": result["corrupted_count"],
            "duplicate_count": result["duplicate_count"],
        },
        source_reference=f"POST /api/cases/{case.id}/scan",
        commit=True,
    )
    return ok(FolderScanResponse(**result).model_dump())


@router.get("/api/cases/{case_id}/inventory")
def get_case_inventory_endpoint(
    evidence_category: Optional[str] = Query(default=None),
    scan_status: Optional[str] = Query(default=None),
    duplicate_status: Optional[str] = Query(default=None),
    case: Case = Depends(require_case_access("view")),
    db: Session = Depends(get_db),
) -> dict:
    """Retrieve scanned evidence inventory for a case with optional filters."""
    repo = PostgresEvidenceRepository(db)
    items = repo.list_inventory_items(
        case_id=str(case.id),
        evidence_category=evidence_category,
        scan_status=scan_status,
        duplicate_status=duplicate_status,
    )
    out = CaseInventoryResponse(
        case_id=str(case.id),
        total_items=len(items),
        items=[InventoryItemResponse(**it) for it in items],
    )
    return ok(out.model_dump())


@router.post("/api/evidence/confirm-import")
def confirm_import_endpoint(
    payload: ConfirmImportRequest,
    background_tasks: BackgroundTasks,
    actor: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Confirm selected scanned files and queue an isolated background import job."""
    case = _verify_case_access(
        db, actor, payload.case_id, "edit", "POST /api/evidence/confirm-import"
    )
    repo = PostgresEvidenceRepository(db)
    try:
        job_info = confirm_and_queue_import(
            payload,
            background_tasks,
            repo,
            confirmed_by_user_id=actor.id,
            confirmed_by_label=actor.username,
        )
    except ImportValidationError as exc:
        raise AppError(code=exc.error_code, message=exc.detail, status_code=exc.status_code) from exc

    log_event(
        db,
        user_id=actor.id,
        case_id=case.id,
        event_type="EVIDENCE_IMPORT_CONFIRMED",
        details={
            "job_id": job_info["job_id"],
            "selected_file_count": len(job_info["selected_file_ids"]),
            "reused_existing_job": job_info.get("reused_existing_job", False),
        },
        source_reference="POST /api/evidence/confirm-import",
        commit=True,
    )
    return ok(ConfirmImportResponse(**job_info).model_dump())


@router.get("/api/import-jobs/{job_id}")
def get_import_job_status_endpoint(
    job_id: str,
    actor: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Retrieve import job progress, row counts, warnings, errors, and timestamps."""
    repo = PostgresEvidenceRepository(db)
    job = repo.get_import_job(job_id)
    if job is None:
        raise NotFoundError(code="JOB_NOT_FOUND", message=f"No import job found for '{job_id}'.")
    _verify_case_access(
        db, actor, UUID(job["case_id"]), "view", f"GET /api/import-jobs/{job_id}"
    )
    return ok(ImportJobStatusResponse(**job).model_dump())


@router.post("/api/import-jobs/{job_id}/retry")
def retry_import_job_endpoint(
    job_id: str,
    background_tasks: BackgroundTasks,
    actor: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Retry a failed or partially failed import job safely (idempotent deduplication)."""
    repo = PostgresEvidenceRepository(db)
    job = repo.get_import_job(job_id)
    if job is None:
        raise NotFoundError(code="JOB_NOT_FOUND", message=f"No import job found for '{job_id}'.")
    case = _verify_case_access(
        db, actor, UUID(job["case_id"]), "edit", f"POST /api/import-jobs/{job_id}/retry"
    )
    try:
        updated = prepare_job_retry(job["job_id"], repo, background_tasks)
    except ImportValidationError as exc:
        raise AppError(code=exc.error_code, message=exc.detail, status_code=exc.status_code) from exc

    log_event(
        db,
        user_id=actor.id,
        case_id=case.id,
        event_type="EVIDENCE_IMPORT_RETRIED",
        details={"job_id": updated["job_id"], "retry_count": updated["retry_count"]},
        source_reference=f"POST /api/import-jobs/{job_id}/retry",
        commit=True,
    )
    return ok(ImportJobStatusResponse(**updated).model_dump())


# ==============================================================================
# Direct Evidence Upload, Metadata, Result & Rejected-Row Export Routes
# ==============================================================================


@router.post("/api/cases/{case_id}/evidence/upload")
async def upload_case_evidence_endpoint(
    file: UploadFile = File(...),
    column_mapping: Optional[str] = Form(default=None),
    case: Case = Depends(require_case_access("edit")),
    actor: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Case-scoped direct evidence upload preserving immutable original bytes."""
    data = await file.read()
    mapping = _parse_column_mapping_json(column_mapping)
    return _handle_direct_upload(
        case=case,
        actor=actor,
        db=db,
        filename=file.filename or "uploaded_file",
        data=data,
        column_mapping=mapping,
        source_reference=f"POST /api/cases/{case.id}/evidence/upload",
    )


@router.post("/api/v1/evidence/upload")
async def upload_evidence_v1_endpoint(
    case_id: UUID = Form(...),
    file: UploadFile = File(...),
    column_mapping: Optional[str] = Form(default=None),
    actor: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Case-scoped v1 direct evidence upload preserving immutable original bytes."""
    case = _verify_case_access(db, actor, case_id, "edit", "POST /api/v1/evidence/upload")
    data = await file.read()
    mapping = _parse_column_mapping_json(column_mapping)
    return _handle_direct_upload(
        case=case,
        actor=actor,
        db=db,
        filename=file.filename or "uploaded_file",
        data=data,
        column_mapping=mapping,
        source_reference="POST /api/v1/evidence/upload",
    )


@router.get("/api/cases/{case_id}/evidence")
def list_case_evidence_endpoint(
    case: Case = Depends(require_case_access("view")),
    db: Session = Depends(get_db),
) -> dict:
    """List primary evidence file metadata records belonging to a case."""
    repo = PostgresEvidenceRepository(db)
    rows = repo.list_case_evidence(case.id)
    return ok(
        {
            "case_id": str(case.id),
            "total": len(rows),
            "items": [EvidenceMetadataResponse(**repo.evidence_to_dict(r)).model_dump() for r in rows],
        }
    )


def _normalize_query_utc(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


@router.get("/api/cases/{case_id}/records")
def list_case_records_endpoint(
    record_type: Optional[str] = Query(default=None),
    evidence_file_id: Optional[UUID] = Query(default=None),
    evidence_record_id: Optional[UUID] = Query(default=None),
    start_time: Optional[datetime] = Query(default=None),
    end_time: Optional[datetime] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    case: Case = Depends(require_case_access("view")),
    db: Session = Depends(get_db),
) -> dict:
    """Retrieve paginated normalized evidence records for an authorized case."""
    if (
        evidence_file_id is not None
        and evidence_record_id is not None
        and evidence_file_id != evidence_record_id
    ):
        raise ValidationDomainError(
            code="VALIDATION_ERROR",
            message="evidence_file_id and evidence_record_id must match when both are provided.",
        )
    parent_file_id = evidence_file_id if evidence_file_id is not None else evidence_record_id

    norm_start = _normalize_query_utc(start_time)
    norm_end = _normalize_query_utc(end_time)
    if norm_start is not None and norm_end is not None and norm_start > norm_end:
        raise ValidationDomainError(
            code="VALIDATION_ERROR",
            message="start_time must be less than or equal to end_time.",
        )

    repo = PostgresEvidenceRepository(db)
    items, total = repo.query_normalized_records_for_case(
        case.id,
        record_type=record_type,
        evidence_file_id=parent_file_id,
        start_time=norm_start,
        end_time=norm_end,
        limit=limit,
        offset=offset,
    )
    out = CaseRecordsResponse(
        case_id=str(case.id),
        total=total,
        limit=limit,
        offset=offset,
        items=[NormalizedRecordOut(**item) for item in items],
    )
    return ok(out.model_dump())


@router.get("/api/v1/evidence/{evidence_id}")
def get_evidence_metadata_endpoint(
    evidence_id: str,
    actor: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Retrieve metadata, SHA-256 hash, classification, and row counts for an evidence ID or external_ref."""
    repo = PostgresEvidenceRepository(db)
    row = repo.get_evidence_record(evidence_id)
    if row is None:
        raise NotFoundError(
            code="EVIDENCE_NOT_FOUND", message=f"No evidence record found for '{evidence_id}'."
        )
    _verify_case_access(db, actor, row.case_id, "view", f"GET /api/v1/evidence/{evidence_id}")
    return ok(EvidenceMetadataResponse(**repo.evidence_to_dict(row)).model_dump())


@router.get("/api/v1/evidence/{evidence_id}/result")
def get_evidence_result_endpoint(
    evidence_id: str,
    actor: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Retrieve reconstructed canonical JSON output including `extracted_data`."""
    repo = PostgresEvidenceRepository(db)
    row = repo.get_evidence_record(evidence_id)
    if row is None:
        raise NotFoundError(
            code="EVIDENCE_NOT_FOUND", message=f"No evidence result found for '{evidence_id}'."
        )
    _verify_case_access(
        db, actor, row.case_id, "view", f"GET /api/v1/evidence/{evidence_id}/result"
    )
    norm_rows = repo.list_normalized_records_for_case(row.case_id, evidence_record_id=row.id)
    rej_rows = repo.list_rejected_rows(evidence_record_id=row.id)
    extracted = reconstruct_extracted_data(
        parser_name=row.parser_name,
        summary_metadata=row.summary_metadata or {},
        normalized_rows=norm_rows,
        rejected_rows=rej_rows,
    )
    payload = EvidenceResultResponse(**repo.evidence_to_dict(row), extracted_data=extracted)
    return ok(payload.model_dump())


@router.get("/api/v1/evidence/{evidence_id}/rejected-rows")
def get_evidence_rejected_rows_endpoint(
    evidence_id: str,
    export_format: Literal["json", "csv"] = Query(default="json", alias="format"),
    actor: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Retrieve or export structured rejected rows for an evidence record."""
    repo = PostgresEvidenceRepository(db)
    row = repo.get_evidence_record(evidence_id)
    if row is None:
        raise NotFoundError(
            code="EVIDENCE_NOT_FOUND", message=f"No evidence record found for '{evidence_id}'."
        )
    _verify_case_access(
        db, actor, row.case_id, "view", f"GET /api/v1/evidence/{evidence_id}/rejected-rows"
    )
    rej_rows = repo.list_rejected_rows(evidence_record_id=row.id)
    if export_format == "csv":
        csv_text = export_rejected_rows_csv(rej_rows)
        return PlainTextResponse(
            content=csv_text,
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="rejected_rows_{row.id}.csv"'
            },
        )
    out = RejectedRowsResponse(
        evidence_id=str(row.id),
        case_id=str(row.case_id),
        total_rejected=len(rej_rows),
        items=[RejectedRowOut(**r) for r in rej_rows],
    )
    return ok(out.model_dump())


@router.post("/api/evidence/column-mapping/preview")
def preview_column_mapping_endpoint(
    payload: ColumnMappingPreviewRequest,
    _: User = Depends(get_current_user),
) -> dict:
    """Validate and preview configurable CSV/XLSX column mapping before import."""
    val_errors = validate_custom_mapping(payload.evidence_category, payload.custom_mapping)
    resolved, missing, unmapped = resolve_column_mapping(
        payload.evidence_category,
        payload.source_columns,
        custom_mapping=payload.custom_mapping if not val_errors else None,
    )
    out = ColumnMappingPreviewResponse(
        evidence_category=payload.evidence_category,
        valid=(len(val_errors) == 0 and len(missing) == 0),
        validation_errors=val_errors,
        resolved_mapping=resolved,
        missing_required_fields=missing,
        unmapped_source_columns=unmapped,
    )
    return ok(out.model_dump())


# ==============================================================================
# All 5 Official Member 2 Analytics APIs (Strictly Case-Authorized & Traceable)
# ==============================================================================


@router.post("/api/analytics/number-profile")
def number_profile_endpoint(
    payload: NumberProfileRequest,
    actor: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Build a source-traceable activity profile for a phone number within a case."""
    case = _verify_case_access(
        db, actor, payload.case_id, "view", "POST /api/analytics/number-profile"
    )
    repo = PostgresEvidenceRepository(db)
    records = repo.list_normalized_records_for_case(
        case.id, record_types=["cdr_record", "caf_record", "whatsapp_message"]
    )
    result = compute_number_profile(
        case_id=str(case.id),
        phone_number=payload.phone_number,
        records=records,
        start_time=payload.start_time,
        end_time=payload.end_time,
        include_samples=payload.include_samples,
    )
    return ok(NumberProfileResponse(**result).model_dump())


@router.post("/api/analytics/top-contacts")
def top_contacts_endpoint(
    payload: TopContactsRequest,
    actor: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Rank top contacts by call count or duration within a case."""
    case = _verify_case_access(
        db, actor, payload.case_id, "view", "POST /api/analytics/top-contacts"
    )
    repo = PostgresEvidenceRepository(db)
    records = repo.list_normalized_records_for_case(case.id, record_types=["cdr_record"])
    result = compute_top_contacts(
        case_id=str(case.id),
        records=records,
        phone_number=payload.phone_number,
        limit=payload.limit,
        rank_by=payload.rank_by,
        start_time=payload.start_time,
        end_time=payload.end_time,
    )
    return ok(TopContactsResponse(**result).model_dump())


@router.post("/api/analytics/time-window")
def time_window_endpoint(
    payload: TimeWindowRequest,
    actor: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Return chronological normalized events inside a UTC time window with source lineage."""
    if payload.end_time < payload.start_time:
        raise ValidationDomainError(
            code="VALIDATION_ERROR",
            message="end_time must be greater than or equal to start_time.",
        )
    case = _verify_case_access(
        db, actor, payload.case_id, "view", "POST /api/analytics/time-window"
    )
    repo = PostgresEvidenceRepository(db)
    records = repo.list_normalized_records_for_case(
        case.id, record_types=payload.record_types
    )
    result = compute_time_window(
        case_id=str(case.id),
        records=records,
        start_time=payload.start_time,
        end_time=payload.end_time,
        record_types=payload.record_types,
        phone_number=payload.phone_number,
        ip_address=payload.ip_address,
        account_number=payload.account_number,
        cell_tower_id=payload.cell_tower_id,
        limit=payload.limit,
        offset=payload.offset,
    )
    return ok(TimeWindowResponse(**result).model_dump())


@router.post("/api/analytics/call-bank-match")
def call_bank_match_endpoint(
    payload: CallBankMatchRequest,
    actor: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Correlate phone calls and bank transactions occurring within a configurable time window."""
    case = _verify_case_access(
        db, actor, payload.case_id, "view", "POST /api/analytics/call-bank-match"
    )
    repo = PostgresEvidenceRepository(db)
    records = repo.list_normalized_records_for_case(
        case.id, record_types=["cdr_record", "bank_transaction"]
    )
    result = compute_call_bank_match(
        case_id=str(case.id),
        records=records,
        window_minutes=payload.window_minutes,
        direction=payload.direction,
        phone_number=payload.phone_number,
        account_number=payload.account_number,
        min_amount=payload.min_amount,
        txn_type=payload.txn_type,
        limit=payload.limit,
    )
    return ok(CallBankMatchResponse(**result).model_dump())


@router.get("/api/cases/{case_id}/cross-case-links")
def cross_case_links_endpoint(
    case: Case = Depends(require_case_access("view")),
    actor: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Discover shared indicators between this case and OTHER cases the actor is authorized to view."""
    repo = PostgresEvidenceRepository(db)
    link_types = ["cdr_record", "ipdr_record", "bank_transaction", "caf_record"]
    src_records = repo.list_normalized_records_for_case(case.id, record_types=link_types)

    authorized_siblings = repo.list_authorized_other_cases(actor, exclude_case_id=case.id)
    other_map = {
        str(sib_id): (
            crime_no,
            repo.list_normalized_records_for_case(sib_id, record_types=link_types),
        )
        for sib_id, crime_no in authorized_siblings
    }
    result = compute_cross_case_links(
        source_case_id=str(case.id),
        source_records=src_records,
        authorized_other_cases=other_map,
    )
    return ok(CrossCaseLinksResponse(**result).model_dump())
