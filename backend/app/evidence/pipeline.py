"""Evidence Router pipeline: identify -> preserve (optional) -> classify -> parse -> normalize -> log."""

from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple
import uuid

from app.evidence.classifier import classify_evidence
from app.evidence.config import PARSER_VERSIONS, ROUTER_VERSION
from app.evidence.file_identifier import FileIdentification, identify_file
from app.evidence.parsers.bank_parser import parse_bank_statement
from app.evidence.parsers.base import ParseResult
from app.evidence.parsers.caf_parser import parse_caf
from app.evidence.parsers.cdr_parser import parse_cdr
from app.evidence.parsers.document_parser import parse_document
from app.evidence.parsers.ipdr_parser import parse_ipdr
from app.evidence.parsers.whatsapp_parser import parse_whatsapp
from app.evidence.storage import (
    append_processing_log,
    find_existing_by_sha256,
    save_metadata_and_result,
    save_original_file,
)


class RejectedUploadError(Exception):
    """Raised when an upload is empty or has an unsupported file format."""

    def __init__(self, status_code: int, error_code: str, detail: str, detected_format: str):
        super().__init__(detail)
        self.status_code = status_code
        self.error_code = error_code
        self.detail = detail
        self.detected_format = detected_format


def route_to_parser(
    filename: str,
    ident: FileIdentification,
    evidence_category: str,
    data: bytes,
    column_mapping: Optional[Dict[str, Any]] = None,
) -> ParseResult:
    """Route an identified and classified evidence payload to its specialized parser."""
    if ident.is_corrupted and ident.detected_format not in ("docx", "xlsx", "pdf"):
        return ParseResult(
            parser_name="unparsed",
            parser_version=ROUTER_VERSION,
            processing_status="failed",
            extracted_record_count=0,
            extracted_data=None,
            errors=[ident.note or "Corrupted file signature"],
        )

    if evidence_category == "cdr_csv":
        return parse_cdr(filename, data, column_mapping=column_mapping)
    if evidence_category == "ipdr_csv":
        return parse_ipdr(filename, data, column_mapping=column_mapping)
    if evidence_category in ("bank_statement_csv", "bank_statement_pdf"):
        return parse_bank_statement(filename, ident.detected_format, data, column_mapping=column_mapping)
    if evidence_category == "caf_pdf":
        return parse_caf(filename, data)
    if evidence_category == "whatsapp_txt":
        return parse_whatsapp(filename, data)
    if evidence_category in ("general_pdf", "docx", "xlsx", "scanned_image"):
        return parse_document(
            filename,
            ident.detected_format,
            evidence_category,
            data,
            column_mapping=column_mapping,
        )

    return ParseResult(
        parser_name="unparsed",
        parser_version=PARSER_VERSIONS["unparsed"],
        processing_status="unsupported",
        extracted_record_count=0,
        extracted_data=None,
        warnings=[f"Evidence classification is '{evidence_category}'; no parser forced"],
        errors=[f"Unable to route evidence category '{evidence_category}' automatically"],
    )


def process_evidence_upload(
    filename: str,
    data: bytes,
    *,
    column_mapping: Optional[Dict[str, Any]] = None,
    save_original: bool = True,
    persist_json: bool = True,
    evidence_id_override: Optional[str] = None,
    known_duplicate_of: Optional[str] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Run the complete Module 2 Evidence Router workflow for one evidence file.

    - Direct uploads pass `save_original=True` (immutable original preserved).
    - Folder imports pass `save_original=False` (read-only source path referenced in place).
    """
    upload_ts = datetime.now(timezone.utc).isoformat()
    ident = identify_file(filename, data)

    if ident.detected_format == "empty":
        raise RejectedUploadError(
            status_code=400,
            error_code="EMPTY_FILE",
            detail="Uploaded file is empty (0 bytes).",
            detected_format="empty",
        )

    if not ident.is_supported and not ident.is_corrupted:
        raise RejectedUploadError(
            status_code=415,
            error_code="UNSUPPORTED_FORMAT",
            detail=ident.note or f"File format '{ident.detected_format}' is not supported.",
            detected_format=ident.detected_format,
        )

    if (
        not ident.is_supported
        and ident.is_corrupted
        and ident.detected_format not in ("docx", "xlsx", "pdf", "xls_legacy")
    ):
        raise RejectedUploadError(
            status_code=415,
            error_code="UNSUPPORTED_FORMAT",
            detail=ident.note or f"File format '{ident.detected_format}' is not supported.",
            detected_format=ident.detected_format,
        )

    evidence_id = evidence_id_override or f"evd-{uuid.uuid4().hex[:16]}"
    duplicate_of = (
        known_duplicate_of
        if known_duplicate_of is not None
        else (find_existing_by_sha256(ident.sha256) if persist_json else None)
    )

    stored_original_path: Optional[str] = None
    if save_original:
        original_path = save_original_file(evidence_id, filename, data)
        stored_original_path = str(original_path)

    if persist_json:
        append_processing_log(
            evidence_id,
            {
                "timestamp": upload_ts,
                "stage": "upload_and_identify",
                "original_filename": filename,
                "stored_original_path": stored_original_path,
                "file_size_bytes": ident.size_bytes,
                "file_hash_sha256": ident.sha256,
                "detected_format": ident.detected_format,
                "is_corrupted": ident.is_corrupted,
                "duplicate_of": duplicate_of,
            },
        )

    if ident.detected_format == "xls_legacy":
        cls_category = "xlsx"
        cls_warnings = [ident.note or "Legacy OLE2 .xls mislabelled as .xlsx"]
        parse_res = ParseResult(
            parser_name="document_parser",
            parser_version=PARSER_VERSIONS["document_parser"],
            processing_status="failed",
            extracted_record_count=0,
            extracted_data=None,
            warnings=cls_warnings,
            errors=[ident.note or "Legacy OLE2 .xls cannot be parsed as OOXML .xlsx"],
        )
    else:
        cls = classify_evidence(ident.detected_format, data, is_corrupted=ident.is_corrupted)
        cls_category = cls.evidence_category
        cls_warnings = list(cls.warnings)
        if ident.note:
            cls_warnings.append(ident.note)
        parse_res = route_to_parser(
            filename,
            ident,
            cls_category,
            data,
            column_mapping=column_mapping,
        )

    warnings = list(dict.fromkeys(cls_warnings + parse_res.warnings))
    if duplicate_of:
        warnings.insert(
            0, f"Duplicate upload detected: SHA-256 matches existing evidence '{duplicate_of}'"
        )

    processing_ts = datetime.now(timezone.utc).isoformat()

    metadata: Dict[str, Any] = {
        "evidence_id": evidence_id,
        "original_filename": filename,
        "stored_original_path": stored_original_path,
        "file_size_bytes": ident.size_bytes,
        "file_hash_sha256": ident.sha256,
        "detected_format": ident.detected_format,
        "evidence_category": cls_category,
        "parser_name": parse_res.parser_name,
        "parser_version": parse_res.parser_version,
        "upload_timestamp": upload_ts,
        "processing_timestamp": processing_ts,
        "processing_status": parse_res.processing_status,
        "extracted_record_count": parse_res.extracted_record_count,
        "warnings": warnings,
        "errors": parse_res.errors,
        "duplicate_of": duplicate_of,
    }

    full_result: Dict[str, Any] = {
        **metadata,
        "extracted_data": parse_res.extracted_data,
    }

    if persist_json:
        save_metadata_and_result(evidence_id, metadata, full_result)
        append_processing_log(
            evidence_id,
            {
                "timestamp": processing_ts,
                "stage": "classify_and_parse",
                "evidence_category": cls_category,
                "parser_name": parse_res.parser_name,
                "parser_version": parse_res.parser_version,
                "processing_status": parse_res.processing_status,
                "extracted_record_count": parse_res.extracted_record_count,
                "warnings_count": len(warnings),
                "errors_count": len(parse_res.errors),
            },
        )

    return metadata, full_result
