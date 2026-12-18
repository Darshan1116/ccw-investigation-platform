"""Tests 1, 2, 3, 4, 6: Password hashing, lockout, logout revocation, inactivity expiry, RBAC."""

from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.models import UserSession
from app.core.security import utc_now
from app.users.models import User


def test_password_stored_hashed_never_plaintext(
    client: TestClient, db: Session, make_user, login_headers
) -> None:
    """Test 1: Passwords are stored as Argon2id hashes, never plaintext."""
    make_user("admin1", "AdminPass!123", role="admin")
    headers = login_headers("admin1", "AdminPass!123")

    raw_pw = "OfficerSecret!999"
    resp = client.post(
        "/api/users",
        headers=headers,
        json={"username": "officer_a", "password": raw_pw, "role": "officer"},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["status"] == "success"
    assert "password_hash" not in body["data"]
    assert "password" not in body["data"]

    user = db.execute(select(User).where(User.username == "officer_a")).scalar_one()
    assert user.password_hash != raw_pw
    assert user.password_hash.startswith("$argon2id$")


def test_wrong_password_fails_and_five_failures_lock_account(
    client: TestClient, db: Session, make_user
) -> None:
    """Test 2: Wrong password fails generically; 5 failures lock the account for 15 minutes."""
    make_user("officer_lock", "CorrectPass!123", role="officer")

    for attempt in range(5):
        resp = client.post(
            "/api/auth/login",
            json={"username": "officer_lock", "password": f"WrongPass{attempt}"},
        )
        assert resp.status_code == 401
        err = resp.json()
        assert err["status"] == "error"
        assert err["error"]["code"] == "AUTH_INVALID"

    # Unknown username returns the exact same generic error code and message.
    unknown_resp = client.post(
        "/api/auth/login",
        json={"username": "nonexistent_user", "password": "SomePassword!1"},
    )
    assert unknown_resp.status_code == 401
    assert unknown_resp.json()["error"]["code"] == "AUTH_INVALID"

    db.expire_all()
    user = db.execute(select(User).where(User.username == "officer_lock")).scalar_one()
    assert user.failed_attempts == 5
    assert user.locked_until is not None
    assert user.locked_until > utc_now()

    # Even the correct password must be rejected while locked.
    locked_resp = client.post(
        "/api/auth/login",
        json={"username": "officer_lock", "password": "CorrectPass!123"},
    )
    assert locked_resp.status_code == 401
    assert locked_resp.json()["error"]["code"] == "AUTH_INVALID"


def test_logout_revokes_token_immediately(
    client: TestClient, make_user, login_headers
) -> None:
    """Test 3: Logging out immediately invalidates the JWT via the server-side session."""
    make_user("officer_logout", "LogoutPass!123", role="officer")
    headers = login_headers("officer_logout", "LogoutPass!123")

    me_before = client.get("/api/auth/me", headers=headers)
    assert me_before.status_code == 200
    assert me_before.json()["data"]["username"] == "officer_logout"

    logout_resp = client.post("/api/auth/logout", headers=headers)
    assert logout_resp.status_code == 200
    assert logout_resp.json()["data"]["logged_out"] is True

    me_after = client.get("/api/auth/me", headers=headers)
    assert me_after.status_code == 401
    assert me_after.json()["error"]["code"] == "AUTH_INVALID"


def test_inactive_session_expires(
    client: TestClient, db: Session, make_user, login_headers
) -> None:
    """Test 4: A session idle longer than SESSION_INACTIVITY_MINUTES is rejected."""
    user = make_user("officer_idle", "IdlePass!123", role="officer")
    headers = login_headers("officer_idle", "IdlePass!123")

    session = db.execute(
        select(UserSession).where(UserSession.user_id == user.id)
    ).scalar_one()
    session.last_activity_at = utc_now() - timedelta(minutes=16)
    db.commit()

    resp = client.get("/api/auth/me", headers=headers)
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "SESSION_EXPIRED"


def test_non_admin_cannot_call_admin_routes(
    client: TestClient, make_user, login_headers
) -> None:
    """Test 6: Officers are blocked with 403 FORBIDDEN on all admin-only endpoints."""
    officer = make_user("officer_std", "OfficerPass!123", role="officer")
    headers = login_headers("officer_std", "OfficerPass!123")

    admin_calls = [
        ("GET", "/api/users", None),
        (
            "POST",
            "/api/users",
            {"username": "new_user", "password": "Password!123", "role": "officer"},
        ),
        ("PATCH", f"/api/users/{officer.id}", {"is_active": False}),
        ("GET", "/api/audit", None),
        ("GET", "/api/audit/verify", None),
        ("GET", "/api/settings/risk_rules", None),
        ("PUT", "/api/settings/risk_rules", {"value": {"threshold": 80}}),
    ]

    for method, path, payload in admin_calls:
        resp = client.request(method, path, headers=headers, json=payload)
        assert resp.status_code == 403, f"{method} {path} returned {resp.status_code}"
        body = resp.json()
        assert body["status"] == "error"
        assert body["data"] == {}
        assert body["error"]["code"] == "FORBIDDEN"
