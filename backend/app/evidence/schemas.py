"""Pydantic v2 schemas for Module 2 evidence routing, workflow, rejection export, and analytics."""

from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field, field_validator


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


# ==============================================================================
# Evidence Metadata & Result Schemas
# ==============================================================================


class EvidenceMetadataResponse(BaseModel):
    evidence_id: str
    external_ref: Optional[str] = None
    case_id: Optional[str] = None
    original_filename: str
    file_size_bytes: int
    file_hash_sha256: str
    detected_format: str
    evidence_category: str
    parser_name: str
    parser_version: str
    upload_timestamp: str
    processing_timestamp: Optional[str] = None
    processing_status: str
    extracted_record_count: int
    rows_read: int = 0
    rows_accepted: int = 0
    rows_rejected: int = 0
    source_type: Optional[str] = None
    warnings: List[str] = Field(default_factory=list)
    errors: List[str] = Field(default_factory=list)
    duplicate_of: Optional[str] = None
    reused_existing: bool = False


class EvidenceResultResponse(EvidenceMetadataResponse):
    extracted_data: Optional[Dict[str, Any]] = None


class RejectedRowOut(BaseModel):
    id: str
    evidence_record_id: str
    record_type: str
    source_file: str
    source_sheet: Optional[str] = None
    source_page: Optional[int] = None
    source_row: Optional[int] = None
    source_sha256: str
    error_code: str
    error_message: str
    raw_payload: Dict[str, Any] = Field(default_factory=dict)
    created_at: Optional[str] = None


class RejectedRowsResponse(BaseModel):
    evidence_id: str
    case_id: str
    total_rejected: int
    items: List[RejectedRowOut] = Field(default_factory=list)


# ==============================================================================
# Folder Inventory & Import Workflow Schemas
# ==============================================================================


class FolderScanRequest(BaseModel):
    folder_path: str = Field(
        default=".",
        min_length=1,
        description="Relative folder path within the officer-assigned case directory",
    )


class InventoryItemResponse(BaseModel):
    file_id: str
    external_ref: Optional[str] = None
    case_id: str
    filename: str
    relative_path: str
    source_path: str
    extension: str
    file_size_bytes: int
    detected_format: str
    evidence_category: str
    file_hash_sha256: str
    scan_status: str  # ready, unsupported, corrupted
    duplicate_status: str  # unique, duplicate
    duplicate_of: Optional[str] = None
    import_status: str  # pending_confirmation, queued, imported, failed, rejected, unavailable
    evidence_id: Optional[str] = None
    scan_notes: List[str] = Field(default_factory=list)
    scanned_at: str


class FolderScanResponse(BaseModel):
    scan_id: str
    case_id: str
    scanned_folder: str
    scan_timestamp: str
    total_files_found: int
    ready_count: int
    unsupported_count: int
    corrupted_count: int
    duplicate_count: int
    items: List[InventoryItemResponse]


class CaseInventoryResponse(BaseModel):
    case_id: str
    total_items: int
    items: List[InventoryItemResponse]


class ImportConfirmationDetails(BaseModel):
    confirmed: bool
    confirmed_by: Optional[str] = None
    notes: Optional[str] = None


class ConfirmImportRequest(BaseModel):
    case_id: UUID
    selected_file_ids: List[str] = Field(..., min_length=1)
    confirmation: ImportConfirmationDetails
    idempotency_key: Optional[str] = Field(default=None, max_length=128)
    column_mapping: Optional[Dict[str, Any]] = None


class ImportJobFileResult(BaseModel):
    file_id: str
    filename: str
    import_status: str
    evidence_id: Optional[str] = None
    reused_existing: bool = False
    rows_read: int = 0
    rows_accepted: int = 0
    rows_rejected: int = 0
    warnings: List[str] = Field(default_factory=list)
    errors: List[str] = Field(default_factory=list)


class ConfirmImportResponse(BaseModel):
    job_id: str
    external_ref: Optional[str] = None
    case_id: str
    status: str
    selected_file_ids: List[str]
    confirmed_by: str
    created_at: str
    reused_existing_job: bool = False


class ImportJobStatusResponse(BaseModel):
    job_id: str
    external_ref: Optional[str] = None
    case_id: str
    status: str
    confirmed_by: str
    confirmation_notes: Optional[str] = None
    selected_file_ids: List[str]
    files_processed: int
    files_pending: int
    rows_read: int
    rows_accepted: int
    rows_rejected: int
    retry_count: int = 0
    errors: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    file_results: List[ImportJobFileResult] = Field(default_factory=list)
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    heartbeat_at: Optional[str] = None


class ColumnMappingPreviewRequest(BaseModel):
    evidence_category: Literal["cdr_csv", "ipdr_csv", "bank_statement_csv", "xlsx"]
    source_columns: List[str] = Field(..., min_length=1)
    custom_mapping: Dict[str, Any] = Field(default_factory=dict)


class ColumnMappingPreviewResponse(BaseModel):
    evidence_category: str
    valid: bool
    validation_errors: List[str] = Field(default_factory=list)
    resolved_mapping: Dict[str, Optional[str]] = Field(default_factory=dict)
    missing_required_fields: List[str] = Field(default_factory=list)
    unmapped_source_columns: List[str] = Field(default_factory=list)


# ==============================================================================
# Analytics API Schemas (All 5 Official Member 2 Endpoints)
# ==============================================================================


class NormalizedRecordOut(BaseModel):
    """Individual normalized evidence record returned by GET /api/cases/{case_id}/records."""

    record_id: str
    evidence_record_id: str
    evidence_file_id: str
    record_type: str
    source_file: str
    source_sheet: Optional[str] = None
    source_page: Optional[int] = None
    source_row: Optional[int] = None
    source_sha256: str
    record_hash_sha256: str
    event_timestamp: Optional[str] = None
    payload: Dict[str, Any] = Field(default_factory=dict)
    is_valid: bool = True


class CaseRecordsResponse(BaseModel):
    """Paginated normalized evidence records response for a case."""

    case_id: str
    total: int
    limit: int
    offset: int
    items: List[NormalizedRecordOut] = Field(default_factory=list)


class SourceRef(BaseModel):
    record_id: Optional[str] = None
    evidence_record_id: str
    evidence_file_id: Optional[str] = None
    record_type: str
    source_file: str
    source_sheet: Optional[str] = None
    source_page: Optional[int] = None
    source_row: Optional[int] = None
    row_number: Optional[int] = None
    source_sha256: str


class NumberProfileRequest(BaseModel):
    case_id: UUID
    phone_number: str = Field(..., min_length=3, max_length=64)
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    include_samples: int = Field(default=20, ge=0, le=200)

    @field_validator("start_time", "end_time")
    @classmethod
    def _normalize_ts(cls, v: Optional[datetime]) -> Optional[datetime]:
        return _ensure_utc(v) if v is not None else None


class NumberProfileResponse(BaseModel):
    case_id: str
    phone_number: str
    normalized_number: str
    total_calls: int
    incoming_calls: int
    outgoing_calls: int
    missed_calls: int
    other_calls: int
    total_duration_seconds: int
    average_duration_seconds: float
    max_duration_seconds: int
    unique_contacts_count: int
    first_seen: Optional[str] = None
    last_seen: Optional[str] = None
    imeis: List[str] = Field(default_factory=list)
    imsis: List[str] = Field(default_factory=list)
    cell_towers: List[Dict[str, Any]] = Field(default_factory=list)
    caf_profiles: List[Dict[str, Any]] = Field(default_factory=list)
    whatsapp_mentions_count: int = 0
    sample_records: List[Dict[str, Any]] = Field(default_factory=list)
    source_refs: List[SourceRef] = Field(default_factory=list)


class TopContactsRequest(BaseModel):
    case_id: UUID
    phone_number: Optional[str] = Field(default=None, min_length=3, max_length=64)
    limit: int = Field(default=10, ge=1, le=100)
    rank_by: Literal["call_count", "total_duration_seconds"] = "call_count"
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None

    @field_validator("start_time", "end_time")
    @classmethod
    def _normalize_ts(cls, v: Optional[datetime]) -> Optional[datetime]:
        return _ensure_utc(v) if v is not None else None


class TopContactEntry(BaseModel):
    contact_number: str
    call_count: int
    incoming_count: int
    outgoing_count: int
    missed_count: int
    total_duration_seconds: int
    first_contact: Optional[str] = None
    last_contact: Optional[str] = None
    shared_towers: List[str] = Field(default_factory=list)
    sample_source_refs: List[SourceRef] = Field(default_factory=list)


class TopContactsResponse(BaseModel):
    case_id: str
    focus_number: Optional[str] = None
    rank_by: str
    total_calls_analyzed: int
    contacts: List[TopContactEntry] = Field(default_factory=list)


class TimeWindowRequest(BaseModel):
    case_id: UUID
    start_time: datetime
    end_time: datetime
    record_types: Optional[List[str]] = None
    phone_number: Optional[str] = None
    ip_address: Optional[str] = None
    account_number: Optional[str] = None
    cell_tower_id: Optional[str] = None
    limit: int = Field(default=200, ge=1, le=1000)
    offset: int = Field(default=0, ge=0)

    @field_validator("start_time", "end_time")
    @classmethod
    def _normalize_ts(cls, v: datetime) -> datetime:
        return _ensure_utc(v)


class TimeWindowEvent(BaseModel):
    event_timestamp: str
    record_type: str
    summary: str
    data: Dict[str, Any]
    source_ref: SourceRef


class TimeWindowResponse(BaseModel):
    case_id: str
    start_time: str
    end_time: str
    total_events: int
    counts_by_type: Dict[str, int] = Field(default_factory=dict)
    events: List[TimeWindowEvent] = Field(default_factory=list)


class CallBankMatchRequest(BaseModel):
    case_id: UUID
    window_minutes: int = Field(default=30, ge=1, le=1440)
    direction: Literal["call_before_txn", "call_after_txn", "both"] = "both"
    phone_number: Optional[str] = None
    account_number: Optional[str] = None
    min_amount: Optional[float] = Field(default=None, ge=0)
    txn_type: Literal["debit", "credit", "both"] = "both"
    limit: int = Field(default=100, ge=1, le=500)


class CallBankMatchItem(BaseModel):
    delta_seconds: float
    relation: str  # call_before_txn | call_after_txn | simultaneous
    call_timestamp: str
    transaction_timestamp: str
    calling_number: Optional[str] = None
    called_number: Optional[str] = None
    call_duration_seconds: Optional[int] = None
    account_number: Optional[str] = None
    debit: Optional[float] = None
    credit: Optional[float] = None
    utr: Optional[str] = None
    description: Optional[str] = None
    call_source_ref: SourceRef
    bank_source_ref: SourceRef


class CallBankMatchResponse(BaseModel):
    case_id: str
    window_minutes: int
    direction: str
    total_calls_checked: int
    total_transactions_checked: int
    total_matches: int
    note: str = "Temporal correlation indicates proximity in time only and does not imply causation or wrongdoing."
    matches: List[CallBankMatchItem] = Field(default_factory=list)


class CrossCaseLinkEntry(BaseModel):
    indicator_type: str  # phone_number | imei | imsi | ip_address | account_number | utr | email
    indicator_value: str
    linked_case_id: str
    linked_crime_number: Optional[str] = None
    source_occurrences: int
    linked_occurrences: int
    source_refs: List[SourceRef] = Field(default_factory=list)
    linked_refs: List[SourceRef] = Field(default_factory=list)


class CrossCaseLinksResponse(BaseModel):
    case_id: str
    authorized_cases_checked: int
    total_links: int
    note: str = (
        "Shared identifiers indicate investigative leads requiring officer validation "
        "and do not establish a connection between individuals or cases."
    )
    links_by_type: Dict[str, int] = Field(default_factory=dict)
    links: List[CrossCaseLinkEntry] = Field(default_factory=list)
