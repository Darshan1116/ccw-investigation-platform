"""Tests 7 & 11: Folder allow-list, traversal/symlink rejection, and read-only SHA-256."""

import os
from pathlib import Path
from uuid import UUID

from fastapi.testclient import TestClient
import pytest

from app.core.errors import PathNotAllowedError
from app.shared import sha256_bytes, sha256_file, validate_case_path


def _create_case(client: TestClient, headers: dict[str, str], crime_number: str) -> str:
    resp = client.post(
        "/api/cases",
        headers=headers,
        json={
            "crime_number": crime_number,
            "crime_date": "2026-12-11",
            "police_station": "Cyber Crime PS",
            "district": "Chennai",
            "description": "Evidence folder test case.",
        },
    )
    assert resp.status_code == 201
    return resp.json()["data"]["id"]


def test_folder_traversal_outside_root_and_symlink_escape_rejected(
    client: TestClient,
    make_user,
    login_headers,
    evidence_root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test 7: Reject ../../etc, absolute path outside EVIDENCE_ROOT, and symlink escape."""
    make_user("admin_f", "AdminPass!123", role="admin")
    headers = login_headers("admin_f", "AdminPass!123")
    case_id = _create_case(client, headers, "CCW-2026-301")

    outside_dir = tmp_path / "outside_secret"
    outside_dir.mkdir(parents=True, exist_ok=True)

    # 1. Path traversal ../../etc
    resp_traversal = client.post(
        f"/api/cases/{case_id}/folder",
        headers=headers,
        json={"folder_path": "../../etc"},
    )
    assert resp_traversal.status_code == 400
    assert resp_traversal.json()["error"]["code"] == "PATH_NOT_ALLOWED"

    # 2. Absolute path outside EVIDENCE_ROOT
    resp_outside = client.post(
        f"/api/cases/{case_id}/folder",
        headers=headers,
        json={"folder_path": str(outside_dir)},
    )
    assert resp_outside.status_code == 400
    assert resp_outside.json()["error"]["code"] == "PATH_NOT_ALLOWED"

    # 3. Symlink (or directory junction on Windows) inside EVIDENCE_ROOT escaping outside.
    # Falls back to simulating realpath resolution if the OS/sandbox blocks symlink creation.
    escape_link = evidence_root / "symlink_escape_case"
    created_link = False
    try:
        os.symlink(outside_dir, escape_link, target_is_directory=True)
        created_link = True
    except OSError:
        if hasattr(os, "name") and os.name == "nt":
            try:
                import _winapi

                _winapi.CreateJunction(str(outside_dir), str(escape_link))
                created_link = True
            except OSError:
                created_link = False

    if not created_link:
        escape_link.mkdir(parents=True, exist_ok=True)
        orig_resolve = Path.resolve
        outside_resolved = orig_resolve(outside_dir, strict=True)

        def _mock_resolve(self: Path, strict: bool = False) -> Path:
            if str(self) == str(escape_link):
                return outside_resolved
            return orig_resolve(self, strict=strict)

        monkeypatch.setattr(Path, "resolve", _mock_resolve)

    resp_symlink = client.post(
        f"/api/cases/{case_id}/folder",
        headers=headers,
        json={"folder_path": str(escape_link)},
    )
    assert resp_symlink.status_code == 400
    assert resp_symlink.json()["error"]["code"] == "PATH_NOT_ALLOWED"


def test_valid_folder_assignment_reassignment_and_validate_case_path(
    client: TestClient, make_user, login_headers, evidence_root: Path, tmp_path: Path
) -> None:
    """Valid folder assignment works; reassignment needs admin+reason; validate_case_path enforces containment."""
    make_user("admin_fr", "AdminPass!123", role="admin")
    make_user("officer_fr", "OfficerPass!123", role="officer")
    admin_hdr = login_headers("admin_fr", "AdminPass!123")
    officer_hdr = login_headers("officer_fr", "OfficerPass!123")

    case_id = _create_case(client, officer_hdr, "CCW-2026-302")
    folder_a = evidence_root / "case_302_a"
    folder_b = evidence_root / "case_302_b"
    folder_a.mkdir()
    folder_b.mkdir()
    (folder_a / "logs").mkdir()
    sample_file = folder_a / "logs" / "cdr.csv"
    sample_file.write_bytes(b"caller,callee,duration\n999,888,12\n")

    # Officer assigns initial folder
    resp1 = client.post(
        f"/api/cases/{case_id}/folder",
        headers=officer_hdr,
        json={"folder_path": str(folder_a)},
    )
    assert resp1.status_code == 200
    assert Path(resp1.json()["data"]["folder_path"]) == folder_a.resolve()

    # Validate shared helper allows valid subpath and blocks escapes
    validated = validate_case_path(UUID(case_id), "logs/cdr.csv")
    assert validated == sample_file.resolve()

    with pytest.raises(PathNotAllowedError):
        validate_case_path(UUID(case_id), "../case_302_b/secret.txt")

    with pytest.raises(PathNotAllowedError):
        validate_case_path(UUID(case_id), str(tmp_path / "abs.txt"))

    # Officer cannot reassign an already-assigned folder
    resp_off_reassign = client.post(
        f"/api/cases/{case_id}/folder",
        headers=officer_hdr,
        json={"folder_path": str(folder_b), "reason": "Trying to change"},
    )
    assert resp_off_reassign.status_code == 403

    # Admin reassignment requires a reason
    resp_adm_no_reason = client.post(
        f"/api/cases/{case_id}/folder",
        headers=admin_hdr,
        json={"folder_path": str(folder_b)},
    )
    assert resp_adm_no_reason.status_code == 422

    # Admin reassignment with reason succeeds
    resp_adm_ok = client.post(
        f"/api/cases/{case_id}/folder",
        headers=admin_hdr,
        json={"folder_path": str(folder_b), "reason": "Consolidated seized disk image."},
    )
    assert resp_adm_ok.status_code == 200
    assert Path(resp_adm_ok.json()["data"]["folder_path"]) == folder_b.resolve()


def test_sha256_file_read_only_preserves_file_hash(evidence_root: Path) -> None:
    """Test 11: File SHA-256 and bytes remain identical after app reads the file."""
    target = evidence_root / "disk_extract.bin"
    raw_bytes = b"FORENSIC_EVIDENCE_PAYLOAD_" * 5000  # >128KB to test streaming chunks
    target.write_bytes(raw_bytes)

    expected_digest = sha256_bytes(raw_bytes)
    first_read = sha256_file(target)
    second_read = sha256_file(target)

    assert first_read == expected_digest
    assert second_read == expected_digest
    assert target.read_bytes() == raw_bytes
