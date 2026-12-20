"""Workflow tests for folder scanning (streaming SHA-256), confirmation, retry, and PG/API contracts."""

import hashlib
from pathlib import Path
import shutil
import sys
from uuid import uuid4

from fastapi import BackgroundTasks
import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.evidence import config as ev_config
from app.evidence.datasets import get_synthetic_datasets_dir
from app.evidence.folder_scanner import FolderAccessError, scan_case_folder
from app.evidence.import_service import (
    ImportValidationError,
    confirm_and_queue_import,
    execute_import_job,
    prepare_job_retry,
)
from app.evidence.repository import JsonFileWorkflowRepository
from app.evidence.schemas import ConfirmImportRequest, ImportConfirmationDetails


def test_folder_scanner_streaming_hash_for_oversized_file_no_placeholders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Oversized files receive a REAL streaming SHA-256 digest and are flagged unsupported."""
    case_dir = tmp_path / "case_big"
    case_dir.mkdir()
    big_file = case_dir / "oversized.csv"
    payload = b"calling_number,called_number,call_timestamp,call_duration_seconds\n" + (b"x" * 2048)
    big_file.write_bytes(payload)
    expected_sha = hashlib.sha256(payload).hexdigest()

    monkeypatch.setattr(ev_config, "CASE_ASSIGNED_FOLDERS", {"CASE-BIG": case_dir})
    import app.evidence.folder_scanner as fs_mod

    monkeypatch.setattr(fs_mod, "MAX_UPLOAD_SIZE_BYTES", 256)

    repo = JsonFileWorkflowRepository(workflow_dir=tmp_path / "wf")
    result = scan_case_folder("CASE-BIG", ".", repo)
    assert result["total_files_found"] == 1
    item = result["items"][0]
    assert item["file_hash_sha256"] == expected_sha
    assert len(item["file_hash_sha256"]) == 64
    assert item["scan_status"] == "unsupported"
    assert any("exceeds processing limit" in n for n in item["scan_notes"])


def test_folder_scan_blocks_traversal_and_preserves_original_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    syn = get_synthetic_datasets_dir()
    case_a = tmp_path / "case_a"
    outside = tmp_path / "outside"
    case_a.mkdir()
    outside.mkdir()
    (outside / "secret.txt").write_text("top secret", encoding="utf-8")

    if syn is not None:
        shutil.copy2(syn / "cdr" / "synthetic_cdr_records.csv", case_a / "cdr_orig.csv")
        (case_a / "sub").mkdir()
        shutil.copy2(syn / "cdr" / "synthetic_cdr_records.csv", case_a / "sub" / "cdr_copy.csv")
    else:
        csv_data = (
            "calling_number,called_number,call_timestamp,call_duration_seconds\n"
            "+91-55500-00101,+91-55500-00202,2026-06-01T10:00:00Z,60\n"
        ).encode("utf-8")
        (case_a / "cdr_orig.csv").write_bytes(csv_data)
        (case_a / "sub").mkdir()
        (case_a / "sub" / "cdr_copy.csv").write_bytes(csv_data)

    before_sha = hashlib.sha256((case_a / "cdr_orig.csv").read_bytes()).hexdigest()

    wf_dir = tmp_path / "wf"
    storage_dir = tmp_path / "storage"
    monkeypatch.setattr(ev_config, "CASE_ASSIGNED_FOLDERS", {"CASE-A": case_a})
    monkeypatch.setattr(ev_config, "STORAGE_DIR", storage_dir)
    monkeypatch.setattr(ev_config, "ORIGINALS_DIR", storage_dir / "originals")
    monkeypatch.setattr(ev_config, "RESULTS_DIR", storage_dir / "results")
    monkeypatch.setattr(ev_config, "LOGS_DIR", storage_dir / "logs")

    repo = JsonFileWorkflowRepository(workflow_dir=wf_dir)

    with pytest.raises(FolderAccessError) as exc_trav:
        scan_case_folder("CASE-A", "../outside", repo)
    assert exc_trav.value.status_code == 403

    with pytest.raises(FolderAccessError) as exc_abs:
        scan_case_folder("CASE-A", str(outside), repo)
    assert exc_abs.value.status_code == 403

    scan = scan_case_folder("CASE-A", ".", repo)
    assert scan["total_files_found"] == 2
    assert scan["duplicate_count"] == 1
    assert scan["ready_count"] == 2

    # Ensure no parsing happened prior to confirmation
    assert not (storage_dir / "results").exists()

    # Confirmation required
    case_uuid = uuid4()
    repo_uuid_key = str(case_uuid)
    monkeypatch.setattr(ev_config, "CASE_ASSIGNED_FOLDERS", {repo_uuid_key: case_a})
    scan_u = scan_case_folder(repo_uuid_key, ".", repo)
    fid = scan_u["items"][0]["file_id"]

    bg = BackgroundTasks()
    with pytest.raises(ImportValidationError) as exc_noconf:
        confirm_and_queue_import(
            ConfirmImportRequest(
                case_id=case_uuid,
                selected_file_ids=[fid],
                confirmation=ImportConfirmationDetails(confirmed=False, confirmed_by="officer1"),
            ),
            bg,
            repo,
        )
    assert exc_noconf.value.error_code == "CONFIRMATION_REQUIRED"

    # Valid confirm & execute
    job_init = confirm_and_queue_import(
        ConfirmImportRequest(
            case_id=case_uuid,
            selected_file_ids=[fid],
            confirmation=ImportConfirmationDetails(confirmed=True, confirmed_by="officer1"),
        ),
        bg,
        repo,
    )
    execute_import_job(job_init["job_id"], repo)
    job = repo.get_import_job(job_init["job_id"])
    assert job["status"] == "completed"
    assert job["files_processed"] == 1

    # Original file untouched
    assert hashlib.sha256((case_a / "cdr_orig.csv").read_bytes()).hexdigest() == before_sha


def test_import_job_retry_validation(tmp_path: Path) -> None:
    repo = JsonFileWorkflowRepository(workflow_dir=tmp_path / "wf")
    job_id = str(uuid4())
    repo.create_import_job(
        {
            "job_id": job_id,
            "case_id": str(uuid4()),
            "status": "completed",
            "selected_file_ids": [],
            "confirmed_by": "officer1",
        }
    )
    bg = BackgroundTasks()
    with pytest.raises(ImportValidationError) as exc_done:
        prepare_job_retry(job_id, repo, bg)
    assert exc_done.value.error_code == "JOB_NOT_RETRYABLE"

    # Failed job IS retryable and increments retry_count
    repo.update_import_job(job_id, {"status": "failed"})
    updated = prepare_job_retry(job_id, repo, bg)
    assert updated["status"] == "queued"
    assert updated["retry_count"] == 1


# ==============================================================================
# Full FastAPI + PostgreSQL Integration Tests (require local PostgreSQL + deps)
# ==============================================================================

try:
    import sqlalchemy  # noqa: F401
    import alembic  # noqa: F401
    import argon2  # noqa: F401
    import jwt  # noqa: F401

    _HAS_PG_STACK = True
except ImportError:
    _HAS_PG_STACK = False


@pytest.mark.skipif(not _HAS_PG_STACK, reason="Platform PostgreSQL/auth dependencies not installed")
def test_api_case_isolation_and_analytics_envelope(
    client, make_user, login_headers, evidence_root: Path
) -> None:
    """Verify ok() envelope, case isolation (403), direct upload, rejected rows CSV, and all 5 analytics APIs."""
    make_user("off_m2_a", "PassA!12345", role="officer")
    make_user("off_m2_b", "PassB!12345", role="officer")
    hdr_a = login_headers("off_m2_a", "PassA!12345")
    hdr_b = login_headers("off_m2_b", "PassB!12345")

    c_resp = client.post(
        "/api/cases",
        headers=hdr_a,
        json={
            "crime_number": "CCW-M2-001",
            "crime_date": "2026-12-10",
            "police_station": "Cyber Crime PS",
            "district": "Chennai",
            "description": "Module 2 integration test case.",
        },
    )
    assert c_resp.status_code == 201
    case_id = c_resp.json()["data"]["id"]

    cdr_bytes = (
        "calling_number,called_number,call_timestamp,call_duration_seconds,call_type\n"
        "+91-55500-00101,+91-55500-00202,2026-06-01T10:00:00Z,120,outgoing\n"
        "+91-55500-00101,+91-55500-00203,BAD-TS,30,outgoing\n"
    ).encode("utf-8")
    up = client.post(
        f"/api/cases/{case_id}/evidence/upload",
        headers=hdr_a,
        files={"file": ("cdr.csv", cdr_bytes, "text/csv")},
    )
    assert up.status_code == 200
    body = up.json()
    assert body["status"] == "success"
    ev_id = body["data"]["evidence_id"]
    assert body["data"]["rows_accepted"] == 1
    assert body["data"]["rows_rejected"] == 1

    # Duplicate upload reuses primary evidence record
    up2 = client.post(
        f"/api/cases/{case_id}/evidence/upload",
        headers=hdr_a,
        files={"file": ("cdr_copy.csv", cdr_bytes, "text/csv")},
    )
    assert up2.status_code == 200
    assert up2.json()["data"]["evidence_id"] == ev_id
    assert up2.json()["data"]["reused_existing"] is True

    # Rejected rows JSON & CSV export
    rej_json = client.get(f"/api/v1/evidence/{ev_id}/rejected-rows", headers=hdr_a)
    assert rej_json.status_code == 200
    assert rej_json.json()["data"]["total_rejected"] == 1
    rej_csv = client.get(f"/api/v1/evidence/{ev_id}/rejected-rows?format=csv", headers=hdr_a)
    assert rej_csv.status_code == 200
    assert "INVALID_TIMESTAMP" in rej_csv.text

    # Official GET /api/cases/{case_id}/records (normalized records, NOT file metadata)
    rec_all = client.get(f"/api/cases/{case_id}/records", headers=hdr_a)
    assert rec_all.status_code == 200
    rec_data = rec_all.json()["data"]
    assert rec_data["total"] == 1
    assert rec_data["limit"] == 50
    assert rec_data["offset"] == 0
    assert len(rec_data["items"]) == 1
    first_rec = rec_data["items"][0]
    assert first_rec["record_id"] != ev_id
    assert first_rec["evidence_record_id"] == ev_id
    assert first_rec["evidence_file_id"] == ev_id
    assert first_rec["record_type"] == "cdr_record"

    # Empty result for unmatched record_type
    rec_empty = client.get(
        f"/api/cases/{case_id}/records?record_type=ipdr_record", headers=hdr_a
    )
    assert rec_empty.status_code == 200
    assert rec_empty.json()["data"]["total"] == 0
    assert rec_empty.json()["data"]["items"] == []

    # Filter by record_type + evidence_file_id + start_time/end_time
    rec_filtered = client.get(
        f"/api/cases/{case_id}/records"
        f"?record_type=cdr_record&evidence_file_id={ev_id}"
        "&start_time=2026-06-01T00:00:00Z&end_time=2026-06-02T00:00:00Z"
        "&limit=1&offset=0",
        headers=hdr_a,
    )
    assert rec_filtered.status_code == 200
    assert rec_filtered.json()["data"]["total"] == 1
    assert len(rec_filtered.json()["data"]["items"]) == 1

    # Invalid pagination & invalid date range rejected (422)
    assert client.get(f"/api/cases/{case_id}/records?limit=0", headers=hdr_a).status_code == 422
    assert client.get(f"/api/cases/{case_id}/records?limit=501", headers=hdr_a).status_code == 422
    assert client.get(f"/api/cases/{case_id}/records?offset=-1", headers=hdr_a).status_code == 422
    assert (
        client.get(
            f"/api/cases/{case_id}/records"
            "?start_time=2026-06-05T00:00:00Z&end_time=2026-06-01T00:00:00Z",
            headers=hdr_a,
        ).status_code
        == 422
    )

    # Analytics endpoints + SourceRef record_id & cross-case disclaimer
    np_resp = client.post(
        "/api/analytics/number-profile",
        headers=hdr_a,
        json={"case_id": case_id, "phone_number": "+91-55500-00101"},
    )
    assert np_resp.status_code == 200
    np_ref = np_resp.json()["data"]["source_refs"][0]
    assert np_ref["record_id"] == first_rec["record_id"]
    assert np_ref["evidence_file_id"] == ev_id
    assert np_ref["evidence_record_id"] == ev_id

    assert (
        client.post(
            "/api/analytics/top-contacts",
            headers=hdr_a,
            json={"case_id": case_id, "phone_number": "+91-55500-00101"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/analytics/time-window",
            headers=hdr_a,
            json={
                "case_id": case_id,
                "start_time": "2026-06-01T00:00:00Z",
                "end_time": "2026-06-02T00:00:00Z",
            },
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/analytics/call-bank-match",
            headers=hdr_a,
            json={"case_id": case_id, "window_minutes": 30},
        ).status_code
        == 200
    )
    cc_resp = client.get(f"/api/cases/{case_id}/cross-case-links", headers=hdr_a)
    assert cc_resp.status_code == 200
    assert cc_resp.json()["data"]["note"] == (
        "Shared identifiers indicate investigative leads requiring officer validation "
        "and do not establish a connection between individuals or cases."
    )

    # Officer B MUST receive 403 FORBIDDEN on every endpoint
    for method, url, payload in [
        ("GET", f"/api/cases/{case_id}/inventory", None),
        ("GET", f"/api/cases/{case_id}/evidence", None),
        ("GET", f"/api/cases/{case_id}/records", None),
        ("GET", f"/api/v1/evidence/{ev_id}", None),
        ("GET", f"/api/v1/evidence/{ev_id}/result", None),
        ("GET", f"/api/v1/evidence/{ev_id}/rejected-rows", None),
        ("GET", f"/api/cases/{case_id}/cross-case-links", None),
        ("POST", "/api/analytics/number-profile", {"case_id": case_id, "phone_number": "+91-55500-00101"}),
        ("POST", "/api/analytics/top-contacts", {"case_id": case_id}),
        ("POST", "/api/analytics/time-window", {"case_id": case_id, "start_time": "2026-06-01T00:00:00Z", "end_time": "2026-06-02T00:00:00Z"}),
        ("POST", "/api/analytics/call-bank-match", {"case_id": case_id}),
    ]:
        resp = client.request(method, url, headers=hdr_b, json=payload)
        assert resp.status_code == 403, f"{method} {url} -> {resp.status_code} {resp.text}"
        assert resp.json()["error"]["code"] == "FORBIDDEN"
