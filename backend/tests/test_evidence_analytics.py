"""Ground-truth accuracy tests for all 5 official Member 2 Analytics APIs."""

import csv
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.evidence.analytics import (
    compute_call_bank_match,
    compute_cross_case_links,
    compute_number_profile,
    compute_time_window,
    compute_top_contacts,
)
from app.evidence.datasets import get_synthetic_datasets_dir
from app.evidence.persistence_adapter import adapt_parse_result
from app.evidence.pipeline import process_evidence_upload


def _load_synthetic_normalized(case_id: str) -> tuple[list[dict], list[dict]]:
    syn = get_synthetic_datasets_dir()
    if syn is None:
        pytest.skip("MODULE2_DATASETS_DIR not set or missing synthetic/ directory")

    norm_rows: list[dict] = []
    for rel in (
        "cdr/synthetic_cdr_records.csv",
        "ipdr/synthetic_ipdr_records.csv",
        "caf/synthetic_caf_digital.pdf",
        "whatsapp/synthetic_whatsapp_chat.txt",
    ):
        p = syn / rel
        meta, full = process_evidence_upload(
            p.name, p.read_bytes(), save_original=False, persist_json=False
        )
        adapted = adapt_parse_result(
            parser_name=meta["parser_name"],
            evidence_category=meta["evidence_category"],
            source_file=rel,
            source_sha256=meta["file_hash_sha256"],
            processing_status=meta["processing_status"],
            extracted_data=full.get("extracted_data"),
        )
        for nr in adapted.normalized_records:
            norm_rows.append(
                {
                    "evidence_record_id": f"ev-{p.stem}",
                    "case_id": case_id,
                    "record_type": nr.record_type,
                    "source_file": nr.source_file,
                    "source_sheet": nr.source_sheet,
                    "source_page": nr.source_page,
                    "source_row": nr.source_row,
                    "source_sha256": nr.source_sha256,
                    "event_timestamp": nr.event_timestamp,
                    "payload": nr.payload,
                }
            )

    with open(syn / "cdr" / "synthetic_cdr_records.csv", "r", encoding="utf-8-sig") as f:
        raw_cdr = list(csv.DictReader(f))
    return norm_rows, raw_cdr


def test_number_profile_and_top_contacts_match_csv_ground_truth() -> None:
    norm_rows, raw_cdr = _load_synthetic_normalized("case-syn-1")

    # Independently pick the most active phone number from raw synthetic CSV
    freq: Counter[str] = Counter()
    for r in raw_cdr:
        freq[r["calling_number"]] += 1
        freq[r["called_number"]] += 1
    busiest_num, expected_calls = freq.most_common(1)[0]

    expected_dur = sum(
        int(r["call_duration_seconds"])
        for r in raw_cdr
        if r["calling_number"] == busiest_num or r["called_number"] == busiest_num
    )

    profile = compute_number_profile(
        case_id="case-syn-1",
        phone_number=busiest_num,
        records=norm_rows,
    )
    assert profile["total_calls"] == expected_calls
    assert profile["total_duration_seconds"] == expected_dur
    assert profile["source_refs"]
    assert all(ref["source_sha256"] for ref in profile["source_refs"])

    # Also verify CAF linkage for +91-55500-00101
    caf_prof = compute_number_profile(
        case_id="case-syn-1",
        phone_number="+91-55500-00101",
        records=norm_rows,
    )
    assert len(caf_prof["caf_profiles"]) == 1
    assert caf_prof["caf_profiles"][0]["caf_number"] == "CAF-SYN-2026-00042"
    assert caf_prof["caf_profiles"][0]["source_ref"]["source_page"] == 1

    # Top contacts for busiest_num
    top = compute_top_contacts(
        case_id="case-syn-1",
        records=norm_rows,
        phone_number=busiest_num,
        limit=5,
        rank_by="call_count",
    )
    assert top["total_calls_analyzed"] == expected_calls
    assert len(top["contacts"]) <= 5
    assert sum(c["call_count"] for c in compute_top_contacts(
        case_id="case-syn-1", records=norm_rows, phone_number=busiest_num, limit=100
    )["contacts"]) == expected_calls


def test_time_window_filters_and_traceability() -> None:
    norm_rows, raw_cdr = _load_synthetic_normalized("case-syn-1")
    start = datetime(2026, 6, 1, 8, 0, 0, tzinfo=timezone.utc)
    end = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)

    expected_cdr_in_window = sum(
        1
        for r in raw_cdr
        if start <= datetime.fromisoformat(r["call_timestamp"].replace("Z", "+00:00")) <= end
    )

    res = compute_time_window(
        case_id="case-syn-1",
        records=norm_rows,
        start_time=start,
        end_time=end,
        record_types=["cdr_record", "ipdr_record"],
    )
    assert res["counts_by_type"].get("cdr_record", 0) == expected_cdr_in_window
    assert res["counts_by_type"].get("ipdr_record", 0) > 0
    # Ensure strictly chronological order
    timestamps = [e["event_timestamp"] for e in res["events"]]
    assert timestamps == sorted(timestamps)
    assert all(e["source_ref"]["source_file"] for e in res["events"])


def test_call_bank_match_temporal_correlation() -> None:
    records = [
        {
            "evidence_record_id": "ev-cdr",
            "record_type": "cdr_record",
            "source_file": "calls.csv",
            "source_row": 2,
            "source_sha256": "1" * 64,
            "event_timestamp": datetime(2026, 6, 1, 10, 0, 0, tzinfo=timezone.utc),
            "payload": {
                "calling_number": "+91-55500-00101",
                "called_number": "+91-55500-00999",
                "call_duration_seconds": 180,
                "call_type": "outgoing",
            },
        },
        {
            "evidence_record_id": "ev-bank",
            "record_type": "bank_transaction",
            "source_file": "bank.pdf",
            "source_page": 2,
            "source_row": 5,
            "source_sha256": "2" * 64,
            "event_timestamp": datetime(2026, 6, 1, 10, 12, 0, tzinfo=timezone.utc),
            "payload": {
                "account_number": "ACCT-1001",
                "debit": 45000.0,
                "credit": None,
                "transaction_id_or_utr": "UTR-998877",
                "description": "UPI transfer",
            },
        },
        {
            "evidence_record_id": "ev-bank",
            "record_type": "bank_transaction",
            "source_file": "bank.pdf",
            "source_page": 3,
            "source_row": 9,
            "source_sha256": "2" * 64,
            "event_timestamp": datetime(2026, 6, 1, 14, 0, 0, tzinfo=timezone.utc),
            "payload": {
                "account_number": "ACCT-1001",
                "debit": 100.0,
                "credit": None,
                "description": "Outside window",
            },
        },
    ]

    res = compute_call_bank_match(
        case_id="case-1",
        records=records,
        window_minutes=30,
        direction="call_before_txn",
        min_amount=1000.0,
        txn_type="debit",
    )
    assert res["total_matches"] == 1
    m = res["matches"][0]
    assert m["delta_seconds"] == 720.0
    assert m["relation"] == "call_before_txn"
    assert m["call_source_ref"]["source_row"] == 2
    assert m["bank_source_ref"]["source_page"] == 2


def test_cross_case_links_enforces_authorized_case_scope() -> None:
    src_records = [
        {
            "evidence_record_id": "ev-a1",
            "record_type": "cdr_record",
            "source_file": "cdr_a.csv",
            "source_row": 1,
            "source_sha256": "a" * 64,
            "payload": {
                "calling_number": "+91-55500-00101",
                "called_number": "+91-55500-00202",
                "imei": "IMEI-SHARED-99",
            },
        }
    ]
    authorized_b = [
        {
            "evidence_record_id": "ev-b1",
            "record_type": "cdr_record",
            "source_file": "cdr_b.csv",
            "source_row": 4,
            "source_sha256": "b" * 64,
            "payload": {
                "calling_number": "+91-55500-00101",
                "called_number": "+91-55500-00888",
                "imei": "IMEI-SHARED-99",
            },
        }
    ]
    # Only pass authorized sibling case-b; unauthorized case-c is NEVER passed in
    res = compute_cross_case_links(
        source_case_id="case-a",
        source_records=src_records,
        authorized_other_cases={"case-b": ("CCW-2026-0002", authorized_b)},
    )
    assert res["authorized_cases_checked"] == 1
    assert res["total_links"] == 2
    types = {lk["indicator_type"] for lk in res["links"]}
    assert types == {"phone_number", "imei"}
    assert all(lk["linked_case_id"] == "case-b" for lk in res["links"])
    assert res["note"] == (
        "Shared identifiers indicate investigative leads requiring officer validation "
        "and do not establish a connection between individuals or cases."
    )


def test_source_ref_includes_record_id_and_parent_file_id() -> None:
    from app.evidence.schemas import (
        CallBankMatchResponse,
        CrossCaseLinksResponse,
        NumberProfileResponse,
        TimeWindowResponse,
        TopContactsResponse,
    )

    records = [
        {
            "id": "11111111-1111-4111-8111-111111111111",
            "evidence_record_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            "record_type": "cdr_record",
            "source_file": "calls.csv",
            "source_row": 7,
            "source_sha256": "1" * 64,
            "event_timestamp": datetime(2026, 6, 1, 10, 0, 0, tzinfo=timezone.utc),
            "payload": {
                "calling_number": "+91-55500-00101",
                "called_number": "+91-55500-00202",
                "call_duration_seconds": 95,
                "call_type": "outgoing",
            },
        },
        {
            "id": "22222222-2222-4222-8222-222222222222",
            "evidence_record_id": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
            "record_type": "bank_transaction",
            "source_file": "bank.pdf",
            "source_page": 2,
            "source_row": 3,
            "source_sha256": "2" * 64,
            "event_timestamp": datetime(2026, 6, 1, 10, 5, 0, tzinfo=timezone.utc),
            "payload": {
                "account_number": "ACCT-1001",
                "debit": 15000.0,
                "credit": None,
                "transaction_id_or_utr": "UTR-1234",
                "description": "Transfer",
            },
        },
    ]

    # 1. Number profile
    prof = NumberProfileResponse(
        **compute_number_profile(
            case_id="case-1", phone_number="+91-55500-00101", records=records
        )
    )
    ref = prof.source_refs[0]
    assert ref.record_id == "11111111-1111-4111-8111-111111111111"
    assert ref.evidence_record_id == "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    assert ref.evidence_file_id == "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    assert ref.source_row == 7
    assert ref.row_number == 7

    # 2. Top contacts
    top = TopContactsResponse(
        **compute_top_contacts(
            case_id="case-1", records=records, phone_number="+91-55500-00101"
        )
    )
    assert top.contacts[0].sample_source_refs[0].record_id == "11111111-1111-4111-8111-111111111111"
    assert top.contacts[0].sample_source_refs[0].evidence_file_id == "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"

    # 3. Time window
    tw = TimeWindowResponse(
        **compute_time_window(
            case_id="case-1",
            records=records,
            start_time=datetime(2026, 6, 1, 9, 0, 0, tzinfo=timezone.utc),
            end_time=datetime(2026, 6, 1, 11, 0, 0, tzinfo=timezone.utc),
        )
    )
    assert tw.events[0].source_ref.record_id == "11111111-1111-4111-8111-111111111111"
    assert tw.events[1].source_ref.record_id == "22222222-2222-4222-8222-222222222222"

    # 4. Call-bank match
    cb = CallBankMatchResponse(
        **compute_call_bank_match(case_id="case-1", records=records, window_minutes=30)
    )
    assert cb.matches[0].call_source_ref.record_id == "11111111-1111-4111-8111-111111111111"
    assert cb.matches[0].bank_source_ref.record_id == "22222222-2222-4222-8222-222222222222"

    # 5. Cross-case links + exact mandatory disclaimer
    cc = CrossCaseLinksResponse(
        **compute_cross_case_links(
            source_case_id="case-1",
            source_records=records[:1],
            authorized_other_cases={"case-2": ("CCW-2026-0002", records[:1])},
        )
    )
    assert cc.note == (
        "Shared identifiers indicate investigative leads requiring officer validation "
        "and do not establish a connection between individuals or cases."
    )
    assert cc.links[0].source_refs[0].record_id == "11111111-1111-4111-8111-111111111111"
    assert cc.links[0].linked_refs[0].evidence_file_id == "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"

    # Missing record id must remain None (never fabricated UUID or empty string)
    no_id_rec = dict(records[0])
    no_id_rec.pop("id")
    prof_no_id = NumberProfileResponse(
        **compute_number_profile(
            case_id="case-1", phone_number="+91-55500-00101", records=[no_id_rec]
        )
    )
    assert prof_no_id.source_refs[0].record_id is None


def test_case_records_and_disclaimer_schemas() -> None:
    from app.evidence.schemas import CaseRecordsResponse, CrossCaseLinksResponse, NormalizedRecordOut

    item = NormalizedRecordOut(
        record_id="11111111-1111-4111-8111-111111111111",
        evidence_record_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        evidence_file_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        record_type="cdr_record",
        source_file="calls.csv",
        source_row=1,
        source_sha256="a" * 64,
        record_hash_sha256="b" * 64,
        payload={"calling_number": "+91-55500-00101"},
        is_valid=True,
    )
    resp = CaseRecordsResponse(case_id="case-1", total=1, limit=50, offset=0, items=[item])
    assert resp.items[0].record_id != resp.items[0].evidence_file_id
    assert CrossCaseLinksResponse(
        case_id="case-1", authorized_cases_checked=0, total_links=0
    ).note == (
        "Shared identifiers indicate investigative leads requiring officer validation "
        "and do not establish a connection between individuals or cases."
    )
