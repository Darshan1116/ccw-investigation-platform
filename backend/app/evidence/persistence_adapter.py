"""Persistence adapter mapping parser outputs into normalized records and rejected rows.

Also provides deterministic reconstruction of `extracted_data` from persisted records
and formula-safe CSV export for rejected rows.
"""

import csv
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import io
import json
from typing import Any, Dict, Iterable, List, Optional, Tuple

from app.evidence.parsers.base import parse_timestamp_flexible


def _to_utc_datetime(raw: Any) -> Optional[datetime]:
    """Convert an ISO string or raw date/time string into timezone-aware UTC datetime."""
    if not raw or not isinstance(raw, str):
        return None
    dt = parse_timestamp_flexible(raw)
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def canonical_record_hash(payload: Dict[str, Any]) -> str:
    """Compute deterministic lowercase SHA-256 hash of a normalized record payload."""
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _classify_row_error_code(message: str) -> str:
    low = message.lower()
    if "timestamp" in low or "date" in low:
        return "INVALID_TIMESTAMP"
    if "ip" in low:
        return "INVALID_IP"
    if "port" in low:
        return "INVALID_PORT"
    if "latitude" in low or "longitude" in low or "out of range" in low or "negative" in low:
        return "OUT_OF_RANGE"
    if "missing" in low:
        return "MISSING_REQUIRED_FIELD"
    if "duration" in low:
        return "INVALID_DURATION"
    if "amount" in low or "debit" in low or "credit" in low:
        return "INVALID_AMOUNT"
    return "VALIDATION_ERROR"


@dataclass
class NormalizedRecordDTO:
    record_type: str
    source_file: str
    source_sheet: Optional[str]
    source_row: Optional[int]
    source_page: Optional[int]
    source_sha256: str
    record_hash_sha256: str
    event_timestamp: Optional[datetime]
    payload: Dict[str, Any]
    is_valid: bool = True
    validation_warnings: List[str] = field(default_factory=list)


@dataclass
class RejectedRowDTO:
    record_type: str
    source_file: str
    source_sheet: Optional[str]
    source_row: Optional[int]
    source_page: Optional[int]
    source_sha256: str
    error_code: str
    error_message: str
    raw_payload: Dict[str, Any]


@dataclass
class AdaptedPersistencePayload:
    summary_metadata: Dict[str, Any]
    normalized_records: List[NormalizedRecordDTO]
    rejected_rows: List[RejectedRowDTO]
    rows_read: int
    rows_accepted: int
    rows_rejected: int


def adapt_parse_result(
    *,
    parser_name: str,
    evidence_category: str,
    source_file: str,
    source_sha256: str,
    processing_status: str,
    extracted_data: Optional[Dict[str, Any]],
    errors: Optional[List[str]] = None,
) -> AdaptedPersistencePayload:
    """Convert any parser's `extracted_data` into normalized records, rejected rows, and summary metadata."""
    normalized: List[NormalizedRecordDTO] = []
    rejected: List[RejectedRowDTO] = []
    summary: Dict[str, Any] = {}
    edata = extracted_data if isinstance(extracted_data, dict) else {}

    def _add_norm(
        record_type: str,
        payload: Dict[str, Any],
        *,
        source_sheet: Optional[str] = None,
        source_row: Optional[int] = None,
        source_page: Optional[int] = None,
        event_timestamp: Optional[datetime] = None,
        is_valid: bool = True,
        validation_warnings: Optional[List[str]] = None,
    ) -> None:
        normalized.append(
            NormalizedRecordDTO(
                record_type=record_type,
                source_file=source_file,
                source_sheet=source_sheet,
                source_row=source_row,
                source_page=source_page,
                source_sha256=source_sha256,
                record_hash_sha256=canonical_record_hash(payload),
                event_timestamp=event_timestamp,
                payload=payload,
                is_valid=is_valid,
                validation_warnings=list(validation_warnings or []),
            )
        )

    def _add_rej(
        record_type: str,
        error_message: str,
        raw_payload: Dict[str, Any],
        *,
        source_sheet: Optional[str] = None,
        source_row: Optional[int] = None,
        source_page: Optional[int] = None,
        error_code: Optional[str] = None,
    ) -> None:
        rejected.append(
            RejectedRowDTO(
                record_type=record_type,
                source_file=source_file,
                source_sheet=source_sheet,
                source_row=source_row,
                source_page=source_page,
                source_sha256=source_sha256,
                error_code=error_code or _classify_row_error_code(error_message),
                error_message=error_message,
                raw_payload=raw_payload,
            )
        )

    if parser_name == "cdr_parser":
        summary = {k: v for k, v in edata.items() if k != "records"}
        records = edata.get("records") or []
        for rec in records:
            row_no = rec.get("row_number")
            row_errs = list(rec.get("row_errors") or [])
            is_valid = bool(rec.get("is_valid", len(row_errs) == 0))
            if is_valid:
                _add_norm(
                    "cdr_record",
                    rec,
                    source_row=row_no,
                    event_timestamp=_to_utc_datetime(rec.get("call_timestamp")),
                    is_valid=True,
                )
            else:
                if row_errs:
                    for err_msg in row_errs:
                        _add_rej("cdr_record", err_msg, rec, source_row=row_no)
                else:
                    _add_rej("cdr_record", "CDR row failed validation", rec, source_row=row_no)
        rows_read = len(records)

    elif parser_name == "ipdr_parser":
        summary = {k: v for k, v in edata.items() if k != "records"}
        records = edata.get("records") or []
        for rec in records:
            row_no = rec.get("row_number")
            row_errs = list(rec.get("row_errors") or [])
            is_valid = bool(rec.get("is_valid", len(row_errs) == 0))
            if is_valid:
                _add_norm(
                    "ipdr_record",
                    rec,
                    source_row=row_no,
                    event_timestamp=_to_utc_datetime(rec.get("start_timestamp")),
                    is_valid=True,
                )
            else:
                if row_errs:
                    for err_msg in row_errs:
                        _add_rej("ipdr_record", err_msg, rec, source_row=row_no)
                else:
                    _add_rej("ipdr_record", "IPDR row failed validation", rec, source_row=row_no)
        rows_read = len(records)

    elif parser_name == "bank_parser":
        summary = {k: v for k, v in edata.items() if k != "transactions"}
        txs = edata.get("transactions") or []
        for tx in txs:
            row_no = tx.get("row_number")
            page_no = tx.get("page_number")
            row_errs = list(tx.get("row_errors") or [])
            is_valid = bool(tx.get("is_valid", len(row_errs) == 0))
            if is_valid:
                _add_norm(
                    "bank_transaction",
                    tx,
                    source_row=row_no,
                    source_page=page_no,
                    event_timestamp=_to_utc_datetime(tx.get("transaction_date")),
                    is_valid=True,
                )
            else:
                if row_errs:
                    for err_msg in row_errs:
                        _add_rej(
                            "bank_transaction",
                            err_msg,
                            tx,
                            source_row=row_no,
                            source_page=page_no,
                        )
                else:
                    _add_rej(
                        "bank_transaction",
                        "Bank transaction failed validation",
                        tx,
                        source_row=row_no,
                        source_page=page_no,
                    )
        rows_read = len(txs)

    elif parser_name == "caf_parser":
        summary = {k: v for k, v in edata.items() if k != "caf_record"}
        caf_rec = edata.get("caf_record")
        if isinstance(caf_rec, dict):
            pages = edata.get("source_pages") or [1]
            payload = {
                **caf_rec,
                "_field_sources": edata.get("field_sources") or {},
            }
            app_date = (caf_rec.get("application_details") or {}).get("application_date")
            _add_norm(
                "caf_record",
                payload,
                source_row=1,
                source_page=pages[0] if pages else 1,
                event_timestamp=_to_utc_datetime(app_date),
                is_valid=(processing_status in ("success", "partial")),
            )
            rows_read = 1
        else:
            rows_read = 0

    elif parser_name == "whatsapp_parser":
        summary = {k: v for k, v in edata.items() if k != "messages"}
        messages = edata.get("messages") or []
        for msg in messages:
            entry_idx = msg.get("entry_index")
            row_errs = list(msg.get("row_errors") or [])
            is_valid = bool(msg.get("is_valid", len(row_errs) == 0))
            if is_valid:
                _add_norm(
                    "whatsapp_message",
                    msg,
                    source_row=entry_idx,
                    event_timestamp=_to_utc_datetime(msg.get("timestamp_iso")),
                    is_valid=True,
                )
            else:
                for err_msg in row_errs:
                    _add_rej("whatsapp_message", err_msg, msg, source_row=entry_idx)
        rows_read = len(messages)

    elif parser_name == "document_parser":
        doc_type = edata.get("document_type")
        if doc_type == "xlsx":
            summary = {k: v for k, v in edata.items() if k != "sheets"}
            sheets = edata.get("sheets") or {}
            rows_read = 0
            for sheet_name, sdata in sheets.items():
                s_rows = sdata.get("rows") or []
                s_row_nums = sdata.get("row_numbers") or list(range(1, len(s_rows) + 1))
                for idx, cells in enumerate(s_rows):
                    excel_row = s_row_nums[idx] if idx < len(s_row_nums) else idx + 1
                    _add_norm(
                        "xlsx_row",
                        {"sheet": sheet_name, "row_number": excel_row, "cells": cells},
                        source_sheet=sheet_name,
                        source_row=excel_row,
                    )
                    rows_read += 1
        elif doc_type == "pdf":
            summary = {k: v for k, v in edata.items() if k != "pages"}
            pages = edata.get("pages") or []
            for pg in pages:
                _add_norm(
                    "pdf_page",
                    pg,
                    source_page=pg.get("page_number"),
                )
            rows_read = len(pages)
        elif doc_type == "docx":
            summary = {k: v for k, v in edata.items() if k not in ("paragraphs", "tables", "ocr_embedded_media")}
            paras = edata.get("paragraphs") or []
            tables = edata.get("tables") or []
            media = edata.get("ocr_embedded_media") or []
            for idx, text in enumerate(paras, start=1):
                _add_norm("docx_paragraph", {"index": idx, "text": text}, source_row=idx)
            for idx, tbl in enumerate(tables, start=1):
                _add_norm("docx_table", {"index": idx, "rows": tbl}, source_row=idx)
            for idx, med in enumerate(media, start=1):
                _add_norm("docx_ocr_media", med, source_row=idx)
            rows_read = len(paras) + len(tables) + len(media)
        elif doc_type == "scanned_image":
            summary = {k: v for k, v in edata.items() if k != "ocr_lines"}
            ocr_lines = edata.get("ocr_lines") or []
            for idx, ln in enumerate(ocr_lines, start=1):
                _add_norm(
                    "ocr_line",
                    ln,
                    source_row=ln.get("line_number", idx),
                    source_page=ln.get("page_number", 1),
                )
            rows_read = len(ocr_lines)
        else:
            summary = dict(edata)
            rows_read = 0
    else:
        summary = dict(edata)
        rows_read = 0

    # If file-level parsing failed with no row-level rejections, record file-level rejection for traceability
    if processing_status in ("failed", "unsupported") and rows_read == 0 and errors:
        for err_msg in errors:
            _add_rej(
                evidence_category or "file",
                err_msg,
                {"source_file": source_file, "processing_status": processing_status},
                error_code="PARSE_ERROR" if processing_status == "failed" else "UNSUPPORTED_CONTENT",
            )

    # Compute unique rejected row coordinates for accurate row counts
    rejected_row_keys = {
        (r.source_sheet or "", r.source_page or 0, r.source_row or 0)
        for r in rejected
        if r.source_row is not None or r.source_page is not None or r.source_sheet is not None
    }
    rows_rejected = len(rejected_row_keys) if rejected_row_keys else (len(rejected) if rows_read == 0 else 0)
    rows_accepted = len(normalized)

    return AdaptedPersistencePayload(
        summary_metadata=summary,
        normalized_records=normalized,
        rejected_rows=rejected,
        rows_read=rows_read,
        rows_accepted=rows_accepted,
        rows_rejected=rows_rejected,
    )


def reconstruct_extracted_data(
    *,
    parser_name: str,
    summary_metadata: Dict[str, Any],
    normalized_rows: Iterable[Dict[str, Any]],
    rejected_rows: Iterable[Dict[str, Any]] = (),
) -> Optional[Dict[str, Any]]:
    """Rebuild the canonical `extracted_data` dict from persisted DB records."""
    norm_list = list(normalized_rows)
    rej_list = list(rejected_rows)
    if not summary_metadata and not norm_list:
        return None

    out = dict(summary_metadata or {})

    if parser_name == "cdr_parser":
        combined = [dict(r["payload"]) for r in norm_list if r["record_type"] == "cdr_record"]
        seen_rej_rows: set[Optional[int]] = set()
        for rej in rej_list:
            row_no = rej.get("source_row")
            if row_no in seen_rej_rows:
                continue
            seen_rej_rows.add(row_no)
            if rej.get("raw_payload"):
                combined.append(dict(rej["raw_payload"]))
        combined.sort(key=lambda x: x.get("row_number") or 0)
        out["records"] = combined
        return out

    if parser_name == "ipdr_parser":
        combined = [dict(r["payload"]) for r in norm_list if r["record_type"] == "ipdr_record"]
        seen_rej_rows = set()
        for rej in rej_list:
            row_no = rej.get("source_row")
            if row_no in seen_rej_rows:
                continue
            seen_rej_rows.add(row_no)
            if rej.get("raw_payload"):
                combined.append(dict(rej["raw_payload"]))
        combined.sort(key=lambda x: x.get("row_number") or 0)
        out["records"] = combined
        return out

    if parser_name == "bank_parser":
        combined = [dict(r["payload"]) for r in norm_list if r["record_type"] == "bank_transaction"]
        seen_rej_rows = set()
        for rej in rej_list:
            row_no = rej.get("source_row")
            if row_no in seen_rej_rows:
                continue
            seen_rej_rows.add(row_no)
            if rej.get("raw_payload"):
                combined.append(dict(rej["raw_payload"]))
        combined.sort(key=lambda x: x.get("row_number") or 0)
        out["transactions"] = combined
        return out

    if parser_name == "caf_parser":
        caf_items = [r["payload"] for r in norm_list if r["record_type"] == "caf_record"]
        if caf_items:
            payload = dict(caf_items[0])
            payload.pop("_field_sources", None)
            out["caf_record"] = payload
        return out

    if parser_name == "whatsapp_parser":
        combined = [dict(r["payload"]) for r in norm_list if r["record_type"] == "whatsapp_message"]
        seen_rej_rows = set()
        for rej in rej_list:
            row_no = rej.get("source_row")
            if row_no in seen_rej_rows:
                continue
            seen_rej_rows.add(row_no)
            if rej.get("raw_payload"):
                combined.append(dict(rej["raw_payload"]))
        combined.sort(key=lambda x: x.get("entry_index") or 0)
        out["messages"] = combined
        return out

    if parser_name == "document_parser":
        doc_type = out.get("document_type")
        if doc_type == "xlsx":
            sheets: Dict[str, Dict[str, Any]] = {}
            for r in norm_list:
                if r["record_type"] != "xlsx_row":
                    continue
                sh = r.get("source_sheet") or r["payload"].get("sheet") or "Sheet1"
                entry = sheets.setdefault(sh, {"non_empty_row_count": 0, "rows": [], "row_numbers": []})
                entry["rows"].append(r["payload"].get("cells", []))
                entry["row_numbers"].append(r.get("source_row") or r["payload"].get("row_number"))
                entry["non_empty_row_count"] += 1
            out["sheets"] = sheets
        elif doc_type == "pdf":
            pages = [dict(r["payload"]) for r in norm_list if r["record_type"] == "pdf_page"]
            pages.sort(key=lambda x: x.get("page_number") or 0)
            out["pages"] = pages
        elif doc_type == "docx":
            paras = [r["payload"]["text"] for r in sorted(norm_list, key=lambda x: x.get("source_row") or 0) if r["record_type"] == "docx_paragraph"]
            tbls = [r["payload"]["rows"] for r in sorted(norm_list, key=lambda x: x.get("source_row") or 0) if r["record_type"] == "docx_table"]
            media = [r["payload"] for r in sorted(norm_list, key=lambda x: x.get("source_row") or 0) if r["record_type"] == "docx_ocr_media"]
            out["paragraphs"] = paras
            out["tables"] = tbls
            out["ocr_embedded_media"] = media
        elif doc_type == "scanned_image":
            ocr_lines = [dict(r["payload"]) for r in norm_list if r["record_type"] == "ocr_line"]
            ocr_lines.sort(key=lambda x: x.get("line_number") or 0)
            out["ocr_lines"] = ocr_lines
        return out

    return out


def _sanitize_csv_cell(value: Any) -> str:
    """Prevent CSV formula injection when exporting rejected rows."""
    text = "" if value is None else str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def export_rejected_rows_csv(rejected_rows: Iterable[Dict[str, Any]]) -> str:
    """Serialize structured rejected rows into a safe downloadable CSV string."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "id",
            "evidence_record_id",
            "record_type",
            "source_file",
            "source_sheet",
            "source_page",
            "source_row",
            "source_sha256",
            "error_code",
            "error_message",
            "raw_payload_json",
        ]
    )
    for row in rejected_rows:
        writer.writerow(
            [
                _sanitize_csv_cell(row.get("id")),
                _sanitize_csv_cell(row.get("evidence_record_id")),
                _sanitize_csv_cell(row.get("record_type")),
                _sanitize_csv_cell(row.get("source_file")),
                _sanitize_csv_cell(row.get("source_sheet")),
                _sanitize_csv_cell(row.get("source_page")),
                _sanitize_csv_cell(row.get("source_row")),
                _sanitize_csv_cell(row.get("source_sha256")),
                _sanitize_csv_cell(row.get("error_code")),
                _sanitize_csv_cell(row.get("error_message")),
                _sanitize_csv_cell(json.dumps(row.get("raw_payload") or {}, ensure_ascii=False)),
            ]
        )
    return buf.getvalue()
