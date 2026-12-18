"""Tests 8, 9, 10 & Settings/Health: Audit completeness, hash chain verify, immutability trigger."""

from pathlib import Path

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.audit.models import AuditEvent


def test_key_actions_create_audit_events_and_chain_verifies(
    client: TestClient, db: Session, make_user, login_headers, evidence_root: Path
) -> None:
    """Tests 8 & 9a: All key actions produce audit events and /api/audit/verify passes."""
    make_user("admin_aud", "AdminPass!123", role="admin")
    officer = make_user("officer_aud", "OfficerPass!123", role="officer")

    admin_hdr = login_headers("admin_aud", "AdminPass!123")
    officer_hdr = login_headers("officer_aud", "OfficerPass!123")

    # Failed login + permission denial
    client.post(
        "/api/auth/login",
        json={"username": "officer_aud", "password": "WrongPassword!"},
    )
    client.get("/api/users", headers=officer_hdr)

    # User create & update
    created_u = client.post(
        "/api/users",
        headers=admin_hdr,
        json={"username": "officer_two", "password": "UserPass!123", "role": "officer"},
    )
    assert created_u.status_code == 201
    new_uid = created_u.json()["data"]["id"]
    assert (
        client.patch(
            f"/api/users/{new_uid}",
            headers=admin_hdr,
            json={"is_active": False},
        ).status_code
        == 200
    )

    # Case create, update, close, reopen
    c_resp = client.post(
        "/api/cases",
        headers=officer_hdr,
        json={
            "crime_number": "CCW-2026-401",
            "crime_date": "2026-12-12",
            "police_station": "Cyber Crime PS",
            "district": "Chennai",
            "description": "Audit completeness check.",
        },
    )
    assert c_resp.status_code == 201
    case_id = c_resp.json()["data"]["id"]

    client.patch(
        f"/api/cases/{case_id}",
        headers=officer_hdr,
        json={"status": "closed"},
    )
    client.post(
        f"/api/cases/{case_id}/reopen",
        headers=officer_hdr,
        json={"reason": "Additional evidence submitted."},
    )

    # Folder assignment & case access grant
    case_dir = evidence_root / "case_401"
    case_dir.mkdir()
    client.post(
        f"/api/cases/{case_id}/folder",
        headers=officer_hdr,
        json={"folder_path": str(case_dir)},
    )
    client.post(
        f"/api/cases/{case_id}/access",
        headers=admin_hdr,
        json={"user_id": str(officer.id), "permission": "edit"},
    )

    # Settings put & get (versioning)
    put_v1 = client.put(
        "/api/settings/scoring_thresholds",
        headers=admin_hdr,
        json={"value": {"high_risk": 75, "medium_risk": 40}},
    )
    assert put_v1.status_code == 200
    assert put_v1.json()["data"]["version"] == 1

    put_v2 = client.put(
        "/api/settings/scoring_thresholds",
        headers=admin_hdr,
        json={"value": {"high_risk": 80, "medium_risk": 45}},
    )
    assert put_v2.status_code == 200
    assert put_v2.json()["data"]["version"] == 2

    get_s = client.get("/api/settings/scoring_thresholds", headers=admin_hdr)
    assert get_s.status_code == 200
    assert get_s.json()["data"]["value"]["high_risk"] == 80

    # Logout
    client.post("/api/auth/logout", headers=officer_hdr)

    # Verify required event types were recorded
    event_types = set(db.execute(select(AuditEvent.event_type)).scalars().all())
    expected_types = {
        "LOGIN_SUCCESS",
        "LOGIN_FAILED",
        "PERMISSION_DENIED",
        "USER_CREATED",
        "USER_UPDATED",
        "CASE_CREATED",
        "CASE_UPDATED",
        "CASE_REOPENED",
        "FOLDER_ASSIGNED",
        "CASE_ACCESS_GRANTED",
        "SETTING_CREATED",
        "SETTING_UPDATED",
        "LOGOUT",
    }
    assert expected_types.issubset(event_types)

    # Filterable & paginated GET /api/audit
    audit_page = client.get(
        f"/api/audit?case_id={case_id}&limit=2&offset=0",
        headers=admin_hdr,
    )
    assert audit_page.status_code == 200
    assert len(audit_page.json()["data"]["items"]) == 2
    assert audit_page.json()["data"]["total"] >= 4

    # Case history endpoint
    history = client.get(f"/api/cases/{case_id}/history", headers=admin_hdr)
    assert history.status_code == 200
    assert history.json()["data"]["total"] >= 4

    # Chain verification passes
    verify_resp = client.get("/api/audit/verify", headers=admin_hdr)
    assert verify_resp.status_code == 200
    assert verify_resp.json()["data"]["valid"] is True
    assert verify_resp.json()["data"]["first_broken_event_id"] is None


def test_tampering_audit_row_makes_verify_report_invalid(
    client: TestClient, db: Session, make_user, login_headers
) -> None:
    """Test 9b: Direct DB tampering breaks the hash chain and verify pinpoints first broken id."""
    make_user("admin_tamper", "AdminPass!123", role="admin")
    admin_hdr = login_headers("admin_tamper", "AdminPass!123")

    client.post(
        "/api/cases",
        headers=admin_hdr,
        json={
            "crime_number": "CCW-2026-402",
            "crime_date": "2026-12-12",
            "police_station": "Cyber Crime PS",
            "district": "Chennai",
            "description": "Tamper test case.",
        },
    )

    events = (
        db.execute(select(AuditEvent).order_by(AuditEvent.occurred_at.asc()))
        .scalars()
        .all()
    )
    assert len(events) >= 2
    target_event = events[0]

    # Simulate an attacker with DB-level privileges bypassing trigger to alter a row.
    db.execute(
        text("ALTER TABLE audit_events DISABLE TRIGGER trg_audit_events_no_update_delete")
    )
    db.execute(
        text("UPDATE audit_events SET event_type = 'TAMPERED_EVENT' WHERE id = :id"),
        {"id": target_event.id},
    )
    db.execute(
        text("ALTER TABLE audit_events ENABLE TRIGGER trg_audit_events_no_update_delete")
    )
    db.commit()

    verify_resp = client.get("/api/audit/verify", headers=admin_hdr)
    assert verify_resp.status_code == 200
    data = verify_resp.json()["data"]
    assert data["valid"] is False
    assert data["first_broken_event_id"] == str(target_event.id)


def test_update_and_delete_on_audit_events_blocked_by_trigger(
    client: TestClient, db: Session, make_user, login_headers
) -> None:
    """Test 10: PostgreSQL trigger blocks both UPDATE and DELETE on audit_events."""
    make_user("admin_trig", "AdminPass!123", role="admin")
    login_headers("admin_trig", "AdminPass!123")

    event = db.execute(select(AuditEvent).limit(1)).scalar_one()

    with pytest.raises(DBAPIError, match="immutable"):
        db.execute(
            text("UPDATE audit_events SET event_type = 'FORGED' WHERE id = :id"),
            {"id": event.id},
        )
    db.rollback()

    with pytest.raises(DBAPIError, match="immutable"):
        db.execute(
            text("DELETE FROM audit_events WHERE id = :id"),
            {"id": event.id},
        )
    db.rollback()


def test_health_endpoint(client: TestClient) -> None:
    """GET /api/health returns standard envelope with DB connectivity status."""
    resp = client.get("/api/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body == {
        "status": "success",
        "data": {"status": "healthy", "database": "connected"},
        "error": None,
    }
