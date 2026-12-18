"""Test 5 & Case Lifecycle: Case isolation, access grants, and status transitions."""

from fastapi.testclient import TestClient


def _create_case_payload(crime_number: str) -> dict:
    return {
        "crime_number": crime_number,
        "crime_date": "2026-12-10T09:30:00Z",
        "police_station": "Cyber Crime PS Chennai",
        "district": "Chennai",
        "description": "Sensitive financial fraud complaint.",
    }


def test_officer_cannot_open_another_officers_case_no_data_leaked(
    client: TestClient, make_user, login_headers
) -> None:
    """Test 5: Officer B gets 403 FORBIDDEN with empty data when accessing Officer A's case."""
    make_user("officer_a", "PassA!12345", role="officer")
    make_user("officer_b", "PassB!12345", role="officer")
    headers_a = login_headers("officer_a", "PassA!12345")
    headers_b = login_headers("officer_b", "PassB!12345")

    create_resp = client.post(
        "/api/cases",
        headers=headers_a,
        json=_create_case_payload("CCW-2026-101"),
    )
    assert create_resp.status_code == 201
    case_id = create_resp.json()["data"]["id"]

    # Officer B listing cases sees zero cases
    list_b = client.get("/api/cases", headers=headers_b)
    assert list_b.status_code == 200
    assert list_b.json()["data"]["cases"] == []

    # Officer B attempting direct GET/PATCH/reopen/history gets 403 and no leaked fields
    for method, url, body in [
        ("GET", f"/api/cases/{case_id}", None),
        ("PATCH", f"/api/cases/{case_id}", {"district": "Tampered"}),
        ("POST", f"/api/cases/{case_id}/reopen", {"reason": "Attempt"}),
        ("GET", f"/api/cases/{case_id}/history", None),
    ]:
        resp = client.request(method, url, headers=headers_b, json=body)
        assert resp.status_code == 403, f"{method} {url} -> {resp.text}"
        parsed = resp.json()
        assert parsed["status"] == "error"
        assert parsed["data"] == {}
        assert parsed["error"]["code"] == "FORBIDDEN"
        assert "Sensitive financial fraud" not in resp.text
        assert "CCW-2026-101" not in resp.text


def test_admin_can_grant_access_and_validate_status_transitions(
    client: TestClient, make_user, login_headers
) -> None:
    """Admin can grant view/edit access; closed->reopened requires mandatory reason."""
    make_user("admin_case", "AdminPass!123", role="admin")
    make_user("owner_off", "OwnerPass!123", role="officer")
    viewer = make_user("viewer_off", "ViewerPass!123", role="officer")

    admin_hdr = login_headers("admin_case", "AdminPass!123")
    owner_hdr = login_headers("owner_off", "OwnerPass!123")
    viewer_hdr = login_headers("viewer_off", "ViewerPass!123")

    case_resp = client.post(
        "/api/cases",
        headers=owner_hdr,
        json=_create_case_payload("CCW-2026-202"),
    )
    assert case_resp.status_code == 201
    case_id = case_resp.json()["data"]["id"]

    # Non-admin cannot grant case access
    deny_grant = client.post(
        f"/api/cases/{case_id}/access",
        headers=owner_hdr,
        json={"user_id": str(viewer.id), "permission": "view"},
    )
    assert deny_grant.status_code == 403

    # Admin grants view-only access
    grant = client.post(
        f"/api/cases/{case_id}/access",
        headers=admin_hdr,
        json={"user_id": str(viewer.id), "permission": "view"},
    )
    assert grant.status_code == 200

    # Viewer can GET, cannot PATCH
    assert client.get(f"/api/cases/{case_id}", headers=viewer_hdr).status_code == 200
    assert (
        client.patch(
            f"/api/cases/{case_id}",
            headers=viewer_hdr,
            json={"district": "Madurai"},
        ).status_code
        == 403
    )

    # Close case as owner
    close_resp = client.patch(
        f"/api/cases/{case_id}",
        headers=owner_hdr,
        json={"status": "closed"},
    )
    assert close_resp.status_code == 200
    assert close_resp.json()["data"]["status"] == "closed"

    # Closed -> open directly is blocked
    bad_transition = client.patch(
        f"/api/cases/{case_id}",
        headers=owner_hdr,
        json={"status": "open"},
    )
    assert bad_transition.status_code == 422
    assert bad_transition.json()["error"]["code"] == "INVALID_STATE_TRANSITION"

    # Closed -> reopened without reason is rejected
    missing_reason = client.post(
        f"/api/cases/{case_id}/reopen",
        headers=owner_hdr,
        json={"reason": ""},
    )
    assert missing_reason.status_code == 422

    # Closed -> reopened with reason succeeds
    reopen_ok = client.post(
        f"/api/cases/{case_id}/reopen",
        headers=owner_hdr,
        json={"reason": "New bank mule account statement received."},
    )
    assert reopen_ok.status_code == 200
    assert reopen_ok.json()["data"]["status"] == "reopened"
