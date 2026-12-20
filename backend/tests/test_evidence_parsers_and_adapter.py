"""Tests for Module 2 parsers, column mapping, persistence adapter, rejected-row CSV, and ground-truth datasets.

External raw and synthetic datasets are accessed strictly read-only via MODULE2_DATASETS_DIR.
"""

import csv
import io
import json
import os
from pathlib import Path
import sys
import zipfile

import openpyxl
import pymupdf
import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.evidence.column_mapping import resolve_column_mapping, validate_custom_mapping
from app.evidence.datasets import get_raw_datasets_dir, get_synthetic_datasets_dir
from app.evidence.file_identifier import identify_file
from app.evidence.parsers.bank_parser import parse_bank_statement
from app.evidence.parsers.caf_parser import parse_caf
from app.evidence.parsers.cdr_parser import parse_cdr
from app.evidence.parsers.document_parser import parse_document
from app.evidence.parsers.ipdr_parser import parse_ipdr
from app.evidence.parsers.whatsapp_parser import parse_whatsapp
from app.evidence.persistence_adapter import (
    adapt_parse_result,
    export_rejected_rows_csv,
    reconstruct_extracted_data,
)
from app.evidence.pipeline import RejectedUploadError, process_evidence_upload

SYN_DIR = get_synthetic_datasets_dir()
RAW_DIR = get_raw_datasets_dir()


def _require_syn() -> Path:
    if SYN_DIR is None:
        pytest.skip("MODULE2_DATASETS_DIR not set or missing synthetic/ directory")
    return SYN_DIR


def _require_raw() -> Path:
    if RAW_DIR is None:
        pytest.skip("MODULE2_DATASETS_DIR not set or missing raw/ directory")
    return RAW_DIR


def test_configurable_column_mapping_cdr_and_validation() -> None:
    custom = {
        "calling_number": "src_msisdn",
        "called_number": "dst_msisdn",
        "call_timestamp": "event_dt",
        "call_duration_seconds": "talk_sec",
    }
    assert validate_custom_mapping("cdr_csv", custom) == []

    # Duplicate target mapping flagged
    dup_errs = validate_custom_mapping(
        "cdr_csv", {"calling_number": "col_a", "called_number": "col_a"}
    )
    assert any("mapped twice" in e for e in dup_errs)

    csv_bytes = (
        "src_msisdn,dst_msisdn,event_dt,talk_sec,extra_note\n"
        "+91-55500-11111,+91-55500-22222,2026-06-01T10:00:00Z,120,ok\n"
    ).encode("utf-8")
    res = parse_cdr("custom_cdr.csv", csv_bytes, column_mapping=custom)
    assert res.processing_status == "success"
    assert res.extracted_record_count == 1
    assert res.extracted_data["unmapped_columns"] == ["extra_note"]
    rec = res.extracted_data["records"][0]
    assert rec["calling_number"] == "+91-55500-11111"
    assert rec["source_line_number"] == 2

    resolved, missing, _ = resolve_column_mapping("cdr_csv", ["foo", "bar"])
    assert len(missing) == 4


def test_cdr_parser_edge_cases_and_rejected_row_export() -> None:
    bad_cdr = (
        "calling_number,called_number,call_timestamp,call_duration_seconds,cell_tower_latitude,cell_tower_longitude\n"
        "+91-55500-00101,+91-55500-00201,2026-06-01T08:00:00Z,45,19.07,72.87\n"
        "+91-55500-00102,,NOT-A-DATE,-10,999.0,72.87\n"
        "=cmd|' /C calc'!A0,+91-55500-00203,BAD,notnum,10.0,200.0\n"
    ).encode("utf-8")
    res = parse_cdr("edge_cdr.csv", bad_cdr)
    assert res.processing_status == "partial"
    assert res.extracted_data["valid_record_count"] == 1
    assert res.extracted_data["invalid_record_count"] == 2

    adapted = adapt_parse_result(
        parser_name=res.parser_name,
        evidence_category="cdr_csv",
        source_file="edge_cdr.csv",
        source_sha256="a" * 64,
        processing_status=res.processing_status,
        extracted_data=res.extracted_data,
        errors=res.errors,
    )
    assert adapted.rows_read == 3
    assert adapted.rows_accepted == 1
    assert adapted.rows_rejected == 2
    assert any(r.error_code == "INVALID_TIMESTAMP" for r in adapted.rejected_rows)
    assert any(r.error_code == "MISSING_REQUIRED_FIELD" for r in adapted.rejected_rows)
    assert any(r.error_code == "OUT_OF_RANGE" for r in adapted.rejected_rows)

    # Verify round-trip reconstruction preserves all rows ordered by row_number
    norm_dicts = [
        {"record_type": r.record_type, "payload": r.payload, "source_row": r.source_row}
        for r in adapted.normalized_records
    ]
    rej_dicts = [
        {
            "id": f"rej-{i}",
            "evidence_record_id": "ev-1",
            "record_type": r.record_type,
            "source_file": r.source_file,
            "source_sheet": r.source_sheet,
            "source_page": r.source_page,
            "source_row": r.source_row,
            "source_sha256": r.source_sha256,
            "error_code": r.error_code,
            "error_message": r.error_message,
            "raw_payload": r.raw_payload,
        }
        for i, r in enumerate(adapted.rejected_rows)
    ]
    rebuilt = reconstruct_extracted_data(
        parser_name="cdr_parser",
        summary_metadata=adapted.summary_metadata,
        normalized_rows=norm_dicts,
        rejected_rows=rej_dicts,
    )
    assert len(rebuilt["records"]) == 3
    assert [r["row_number"] for r in rebuilt["records"]] == [1, 2, 3]

    # Verify CSV export neutralizes formula injection
    csv_out = export_rejected_rows_csv(rej_dicts)
    assert "'=cmd|" in csv_out or "raw_payload_json" in csv_out
    reader = list(csv.DictReader(io.StringIO(csv_out)))
    assert len(reader) == len(rej_dicts)


def test_ipdr_parser_validation_and_persistence_adapter() -> None:
    ipdr_bytes = (
        "subscriber_id,source_ip,destination_ip,source_port,destination_port,protocol,start_timestamp,end_timestamp,bytes_uploaded,bytes_downloaded\n"
        "SUB-1,192.0.2.10,203.0.113.5,50000,443,TCP,2026-06-01T10:00:00Z,2026-06-01T10:05:00Z,100,500\n"
        "SUB-2,999.999.1.1,203.0.113.5,70000,443,TCP,2026-06-01T10:10:00Z,2026-06-01T10:00:00Z,-5,10\n"
    ).encode("utf-8")
    res = parse_ipdr("edge_ipdr.csv", ipdr_bytes)
    assert res.processing_status == "partial"
    assert res.extracted_data["valid_record_count"] == 1
    assert res.extracted_data["invalid_record_count"] == 1

    adapted = adapt_parse_result(
        parser_name="ipdr_parser",
        evidence_category="ipdr_csv",
        source_file="edge_ipdr.csv",
        source_sha256="b" * 64,
        processing_status=res.processing_status,
        extracted_data=res.extracted_data,
    )
    assert adapted.rows_accepted == 1
    assert adapted.rows_rejected == 1
    assert adapted.normalized_records[0].payload["total_bytes"] == 600


def test_bank_csv_parser_and_xlsx_row_traceability() -> None:
    bank_csv = (
        "txn_date,narration,withdrawal,deposit,closing_balance,utr\n"
        "2026-06-01,UPI/DR/1234567890,500.00,0,9500.00,1234567890\n"
        "INVALID-DATE,No amount row,,,,\n"
    ).encode("utf-8")
    res = parse_bank_statement("bank.csv", "csv", bank_csv)
    assert res.processing_status == "partial"
    assert res.extracted_data["valid_record_count"] == 1
    assert res.extracted_data["invalid_record_count"] == 1

    # XLSX with blank row at Excel row 2 to verify true Excel row numbers are preserved
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Ledger"
    ws.append(["date", "amount"])  # row 1
    ws.append([None, None])  # row 2 (blank)
    ws.append(["2026-06-01", 2500])  # row 3
    buf = io.BytesIO()
    wb.save(buf)
    xlsx_res = parse_document("ledger.xlsx", "xlsx", "xlsx", buf.getvalue())
    assert xlsx_res.processing_status == "success"
    assert xlsx_res.extracted_data["sheets"]["Ledger"]["row_numbers"] == [1, 3]

    adapted = adapt_parse_result(
        parser_name="document_parser",
        evidence_category="xlsx",
        source_file="ledger.xlsx",
        source_sha256="c" * 64,
        processing_status=xlsx_res.processing_status,
        extracted_data=xlsx_res.extracted_data,
    )
    assert [(r.source_sheet, r.source_row) for r in adapted.normalized_records] == [
        ("Ledger", 1),
        ("Ledger", 3),
    ]


def test_whatsapp_line_traceability_and_invalid_timestamp() -> None:
    wa = (
        "01/06/2026, 09:00 - Aarav: Hello\n"
        "continuation line two\n"
        "99/99/2026, 99:99 - Bob: bad ts line\n"
    ).encode("utf-8")
    res = parse_whatsapp("chat.txt", wa)
    assert res.processing_status == "partial"
    msgs = res.extracted_data["messages"]
    assert msgs[0]["source_line_start"] == 1
    assert msgs[0]["source_line_end"] == 2
    assert msgs[0]["is_multiline"] is True
    assert msgs[1]["is_valid"] is False
    assert msgs[1]["source_line_start"] == 3


def test_empty_and_unsupported_upload_rejected() -> None:
    with pytest.raises(RejectedUploadError) as exc_empty:
        process_evidence_upload("empty.csv", b"", save_original=False, persist_json=False)
    assert exc_empty.value.error_code == "EMPTY_FILE"

    with pytest.raises(RejectedUploadError) as exc_exe:
        process_evidence_upload("bin.exe", b"MZ\x90\x00\x03\x00", save_original=False, persist_json=False)
    assert exc_exe.value.error_code == "UNSUPPORTED_FORMAT"


def test_synthetic_datasets_ground_truth_and_traceability() -> None:
    syn = _require_syn()

    # 1. CDR
    cdr_path = syn / "cdr" / "synthetic_cdr_records.csv"
    cdr_meta, cdr_full = process_evidence_upload(
        cdr_path.name, cdr_path.read_bytes(), save_original=False, persist_json=False
    )
    assert cdr_meta["evidence_category"] == "cdr_csv"
    assert cdr_meta["extracted_record_count"] == 120
    assert cdr_full["extracted_data"]["valid_record_count"] == 120

    # 2. IPDR
    ipdr_path = syn / "ipdr" / "synthetic_ipdr_records.csv"
    ipdr_meta, ipdr_full = process_evidence_upload(
        ipdr_path.name, ipdr_path.read_bytes(), save_original=False, persist_json=False
    )
    assert ipdr_meta["evidence_category"] == "ipdr_csv"
    assert ipdr_meta["extracted_record_count"] == 120
    assert ipdr_full["extracted_data"]["valid_record_count"] == 120

    # 3. Digital CAF against ground truth JSON
    caf_path = syn / "caf" / "synthetic_caf_digital.pdf"
    gt = json.loads((syn / "caf" / "synthetic_caf_ground_truth.json").read_text(encoding="utf-8"))
    caf_meta, caf_full = process_evidence_upload(
        caf_path.name, caf_path.read_bytes(), save_original=False, persist_json=False
    )
    assert caf_meta["evidence_category"] == "caf_pdf"
    assert caf_meta["processing_status"] == "success"
    rec = caf_full["extracted_data"]["caf_record"]
    assert rec["application_details"]["caf_number"] == gt["application_details"]["caf_number"]
    assert rec["connection_information"]["allotted_mobile_number"] == gt["connection_information"]["allotted_mobile_number"]
    assert caf_full["extracted_data"]["field_sources"]["application_details.caf_number"] == 1

    # 4. WhatsApp
    wa_path = syn / "whatsapp" / "synthetic_whatsapp_chat.txt"
    wa_meta, wa_full = process_evidence_upload(
        wa_path.name, wa_path.read_bytes(), save_original=False, persist_json=False
    )
    assert wa_meta["evidence_category"] == "whatsapp_txt"
    assert wa_meta["extracted_record_count"] == 60
    assert wa_full["extracted_data"]["participant_count"] == 5


def test_raw_bank_pdf_page_number_traceability() -> None:
    raw = _require_raw()
    p1 = raw / "bank" / "synthetic_agamiai_indian_bank_statements" / "India_Bank_Statement_Digital_Type1" / "00001.pdf"
    if not p1.exists():
        pytest.skip("Raw bank Type 1 PDF not present under MODULE2_DATASETS_DIR")
    meta, full = process_evidence_upload(
        p1.name, p1.read_bytes(), save_original=False, persist_json=False
    )
    assert meta["evidence_category"] == "bank_statement_pdf"
    assert meta["processing_status"] == "success"
    txs = full["extracted_data"]["transactions"]
    assert len(txs) > 0
    assert all(isinstance(tx.get("page_number"), int) and tx["page_number"] >= 1 for tx in txs)
