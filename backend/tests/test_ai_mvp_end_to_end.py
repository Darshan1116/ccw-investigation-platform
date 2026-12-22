"""Comprehensive offline MVP tests for Member 3 — AI Intelligence Module.

Uses `InMemoryAIRepository` and `MockLLMProvider` so every feature (chat, session
history, authorization, cross-case isolation, Member 2 analytics tools, citation
validation, Tamil/Tanglish prompts, summarization, versioned plan revision,
officer approval, PDF & DOCX generation) is genuinely executed without requiring
a running PostgreSQL or Ollama server.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from pathlib import Path
import sys
from types import SimpleNamespace
from typing import Literal
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.ai.citations import validate_citations
from app.ai.repository import InMemoryAIRepository
from app.ai.router import (
    get_ai_repository,
    get_case_access_checker,
    router as ai_router,
)
from app.ai.runtime import MockLLMProvider, OllamaProvider, get_llm_provider
from app.ai.tools import execute_tool
from app.core.config import get_settings
from app.core.errors import ForbiddenError, NotFoundError, ValidationDomainError, register_exception_handlers
from app.shared import get_current_user


def _make_user(username: str, role: str = "officer") -> SimpleNamespace:
    return SimpleNamespace(id=uuid4(), username=username, role=role)


def _seed_synthetic_case(
    repo: InMemoryAIRepository,
    *,
    case_id: UUID,
    crime_number: str,
    owner: SimpleNamespace,
    include_bank: bool = True,
    shared_phone: str | None = None,
) -> dict[str, UUID]:
    repo.seed_case(
        case_id=case_id,
        crime_number=crime_number,
        created_by=owner.id,
        police_station="Cyber Crime PS - Chennai Central",
        district="Chennai",
        description="Synthetic UPI phishing complaint for AI MVP verification.",
    )
    cdr_file_id = uuid4()
    cdr_sha = hashlib.sha256(f"cdr-{crime_number}".encode()).hexdigest()
    repo.add_evidence_file(
        case_id,
        {
            "evidence_id": str(cdr_file_id),
            "original_filename": "cdr_records.csv",
            "evidence_category": "cdr_csv",
            "processing_status": "success",
            "extracted_record_count": 3,
            "file_hash_sha256": cdr_sha,
        },
    )

    hot_number = shared_phone or "+91-55500-00999"
    cdr_rows = [
        (1, "+91-55500-00101", hot_number, datetime(2026, 6, 1, 2, 15, tzinfo=timezone.utc), 180, "outgoing"),
        (2, hot_number, "+91-55500-00101", datetime(2026, 6, 1, 2, 45, tzinfo=timezone.utc), 240, "incoming"),
        (3, "+91-55500-00101", "+91-55500-00202", datetime(2026, 6, 1, 14, 10, tzinfo=timezone.utc), 60, "outgoing"),
    ]
    first_cdr_rec_id = uuid4()
    for idx, (row_no, calling, called, ts, dur, ctype) in enumerate(cdr_rows):
        rec_id = first_cdr_rec_id if idx == 0 else uuid4()
        repo.add_normalized_record(
            case_id,
            {
                "id": str(rec_id),
                "case_id": str(case_id),
                "evidence_record_id": str(cdr_file_id),
                "record_type": "cdr_record",
                "source_file": "cdr_records.csv",
                "source_sheet": None,
                "source_page": None,
                "source_row": row_no,
                "source_sha256": cdr_sha,
                "record_hash_sha256": hashlib.sha256(f"{rec_id}".encode()).hexdigest(),
                "event_timestamp": ts,
                "payload": {
                    "calling_number": calling,
                    "called_number": called,
                    "call_timestamp": ts.isoformat(),
                    "call_duration_seconds": dur,
                    "call_type": ctype,
                },
                "is_valid": True,
            },
        )

    bank_file_id = uuid4()
    if include_bank:
        bank_sha = hashlib.sha256(f"bank-{crime_number}".encode()).hexdigest()
        repo.add_evidence_file(
            case_id,
            {
                "evidence_id": str(bank_file_id),
                "original_filename": "bank_statement.csv",
                "evidence_category": "bank_statement_csv",
                "processing_status": "success",
                "extracted_record_count": 1,
                "file_hash_sha256": bank_sha,
            },
        )
        bank_ts = datetime(2026, 6, 1, 2, 25, tzinfo=timezone.utc)  # 10 min after call 1
        repo.add_normalized_record(
            case_id,
            {
                "id": str(uuid4()),
                "case_id": str(case_id),
                "evidence_record_id": str(bank_file_id),
                "record_type": "bank_transaction",
                "source_file": "bank_statement.csv",
                "source_sheet": None,
                "source_page": None,
                "source_row": 2,
                "source_sha256": bank_sha,
                "record_hash_sha256": hashlib.sha256(b"bank-rec-1").hexdigest(),
                "event_timestamp": bank_ts,
                "payload": {
                    "account_number": "ACCT-998877",
                    "transaction_date": bank_ts.isoformat(),
                    "debit": 45000.0,
                    "credit": None,
                    "transaction_id_or_utr": "UTR20260601001",
                    "description": "UPI transfer",
                },
                "is_valid": True,
            },
        )

    return {
        "cdr_file_id": cdr_file_id,
        "first_cdr_rec_id": first_cdr_rec_id,
        "bank_file_id": bank_file_id,
    }


def _build_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider=None,
):
    docs_dir = tmp_path / "ai_docs"
    docs_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("AI_DOCUMENTS_DIR", str(docs_dir))
    get_settings.cache_clear()

    repo = InMemoryAIRepository()
    officer_a = _make_user("officer_arun", "officer")
    officer_b = _make_user("officer_priya", "officer")
    admin = _make_user("ccw_admin", "admin")

    case_a = uuid4()
    case_b = uuid4()
    ids_a = _seed_synthetic_case(
        repo, case_id=case_a, crime_number="CCW-2026-0001", owner=officer_a, include_bank=True
    )
    _seed_synthetic_case(
        repo, case_id=case_b, crime_number="CCW-2026-0002", owner=officer_b, include_bank=False, shared_phone="+91-55500-00999"
    )

    state = {"actor": officer_a}
    active_provider = provider or MockLLMProvider()

    def _check_access(
        cid: UUID, actor: SimpleNamespace, perm: Literal["view", "edit"], _src: str
    ) -> None:
        info = repo.get_case_info(cid)
        if info is None:
            raise NotFoundError(code="CASE_NOT_FOUND", message="Case not found.")
        if actor.role == "admin" or info["created_by"] == str(actor.id):
            return
        granted = repo.case_access.get((str(cid), str(actor.id)))
        ok_perm = (perm == "view" and granted in ("view", "edit")) or (
            perm == "edit" and granted == "edit"
        )
        if not ok_perm:
            raise ForbiddenError("You do not have permission to access this case.")

    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(ai_router)
    app.dependency_overrides[get_ai_repository] = lambda: repo
    app.dependency_overrides[get_current_user] = lambda: state["actor"]
    app.dependency_overrides[get_llm_provider] = lambda: active_provider
    app.dependency_overrides[get_case_access_checker] = lambda: _check_access

    return TestClient(app), repo, state, officer_a, officer_b, admin, case_a, case_b, ids_a, docs_dir


def test_chat_tool_calling_history_and_citations(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, repo, _, _, _, _, case_a, _, _, _ = _build_env(tmp_path, monkeypatch)

    resp = client.post(
        "/api/ai/chat",
        json={"case_id": str(case_a), "message": "Who are the top five contacts?", "language": "en"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["tool_used"] == "get_top_contacts"
    assert data["grounding_status"] == "verified"
    assert len(data["citations"]) >= 1
    assert data["rejected_citations_count"] == 0
    assert data["citations"][0]["case_id"] == str(case_a)
    session_id = data["session_id"]

    # Second turn in same session (call-to-bank correlation)
    resp2 = client.post(
        "/api/ai/chat",
        json={
            "case_id": str(case_a),
            "session_id": session_id,
            "message": "Is there any relation between calls and bank transactions?",
            "language": "en",
        },
    )
    assert resp2.status_code == 200
    d2 = resp2.json()["data"]
    assert d2["tool_used"] == "match_call_to_bank"
    assert d2["grounding_status"] == "verified"

    # Verify session & message history persisted
    hist = client.get(f"/api/ai/sessions/{session_id}/messages")
    assert hist.status_code == 200
    assert hist.json()["data"]["total"] == 4  # 2 user + 2 assistant messages
    assert len(repo.model_sessions) == 2


def test_tamil_tanglish_time_window_and_unsupported_questions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, _, _, _, _, case_a, _, _, _ = _build_env(tmp_path, monkeypatch)

    # Tamil prompt
    r_ta = client.post(
        "/api/ai/chat",
        json={"case_id": str(case_a), "message": "முக்கிய தொடர்புகள் காட்டு", "language": "ta"},
    )
    assert r_ta.status_code == 200
    assert r_ta.json()["data"]["tool_used"] == "get_top_contacts"
    assert r_ta.json()["data"]["grounding_status"] == "verified"

    # Tanglish prompt
    r_tn = client.post(
        "/api/ai/chat",
        json={"case_id": str(case_a), "message": "top 5 contact kaatu", "language": "ta-Latn"},
    )
    assert r_tn.status_code == 200
    assert r_tn.json()["data"]["tool_used"] == "get_top_contacts"

    # Time window (2 AM to 4 AM)
    r_win = client.post(
        "/api/ai/chat",
        json={"case_id": str(case_a), "message": "Show calls between 2 AM and 4 AM", "language": "en"},
    )
    assert r_win.status_code == 200
    assert r_win.json()["data"]["tool_used"] == "get_calls_in_time_window"
    assert r_win.json()["data"]["grounding_status"] == "verified"

    # Unsupported question — refuses to fabricate
    r_unsup = client.post(
        "/api/ai/chat",
        json={"case_id": str(case_a), "message": "What is the weather in Chennai tomorrow?", "language": "en"},
    )
    assert r_unsup.status_code == 200
    assert r_unsup.json()["data"]["grounding_status"] == "unsupported"
    assert r_unsup.json()["data"]["citations"] == []


def test_cross_case_authorization_and_session_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, repo, state, officer_a, officer_b, admin, case_a, case_b, _, _ = _build_env(
        tmp_path, monkeypatch
    )

    # Officer A creates a chat session, plan, and document in Case A
    chat_a = client.post(
        "/api/ai/chat",
        json={"case_id": str(case_a), "message": "Summarize the available evidence"},
    ).json()["data"]
    sess_a = chat_a["session_id"]
    plan_a = client.post(f"/api/ai/cases/{case_a}/plans", json={}).json()["data"]
    step_a = plan_a["steps"][0]["id"]
    doc_a = client.post(
        f"/api/ai/cases/{case_a}/documents",
        json={"document_type": "case_summary", "format": "pdf"},
    ).json()["data"]

    # Switch to Officer B (no access to Case A)
    state["actor"] = officer_b
    assert client.post("/api/ai/chat", json={"case_id": str(case_a), "message": "top contacts"}).status_code == 403
    assert client.get(f"/api/ai/cases/{case_a}/sessions").status_code == 403
    assert client.get(f"/api/ai/sessions/{sess_a}/messages").status_code == 403
    assert client.post(
        "/api/ai/chat",
        json={"case_id": str(case_b), "session_id": sess_a, "message": "hi"},
    ).status_code == 403
    assert client.post(f"/api/ai/cases/{case_a}/summary").status_code == 403
    assert client.get(f"/api/ai/cases/{case_a}/plans").status_code == 403
    assert client.post(
        f"/api/ai/plans/{plan_a['id']}/steps/{step_a}/decision",
        json={"status": "Approved", "officer_decision": "Unauthorized"},
    ).status_code == 403
    assert client.get(f"/api/ai/documents/{doc_a['id']}/download").status_code == 403

    # Officer A running cross-case links does NOT see Officer B's unauthorized Case B
    state["actor"] = officer_a
    x_a = client.post(
        "/api/ai/chat",
        json={"case_id": str(case_a), "message": "Find common identifiers across accessible cases"},
    ).json()["data"]
    assert x_a["tool_used"] == "find_common_identifiers"
    assert x_a["grounding_status"] == "unsupported"  # no authorized sibling cases

    # Admin CAN see shared identifier between Case A and Case B
    state["actor"] = admin
    x_admin = client.post(
        "/api/ai/chat",
        json={"case_id": str(case_a), "message": "Find common identifiers across accessible cases"},
    ).json()["data"]
    assert x_admin["tool_used"] == "find_common_identifiers"
    assert x_admin["grounding_status"] == "verified"
    assert len(x_admin["citations"]) >= 1


def test_citation_validation_rejects_fabricated_and_cross_case_refs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, repo, _, _, _, _, case_a, case_b, ids_a, _ = _build_env(tmp_path, monkeypatch)

    valid_ref = {
        "case_id": str(case_a),
        "evidence_file_id": str(ids_a["cdr_file_id"]),
        "record_id": str(ids_a["first_cdr_rec_id"]),
        "source_file": "cdr_records.csv",
        "row_number": 1,
    }
    fake_ref = {
        "case_id": str(case_a),
        "evidence_file_id": str(uuid4()),
        "record_id": str(uuid4()),
        "source_file": "invented.csv",
        "row_number": 999,
    }
    wrong_case_ref = {**valid_ref, "case_id": str(case_b)}

    cites, rejected, status = validate_citations(
        case_id=case_a,
        candidate_refs=[valid_ref, fake_ref, wrong_case_ref],
        returned_refs=[valid_ref],
        repo=repo,
    )
    assert len(cites) == 1
    assert rejected == 2
    assert status == "partial"

    # Only fake citation -> unsupported
    cites2, rejected2, status2 = validate_citations(
        case_id=case_a,
        candidate_refs=[fake_ref],
        returned_refs=[valid_ref],
        repo=repo,
    )
    assert cites2 == []
    assert rejected2 == 1
    assert status2 == "unsupported"


def test_disallowed_tool_rejected_and_case_id_enforced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, repo, _, officer_a, _, _, case_a, case_b, _, _ = _build_env(tmp_path, monkeypatch)

    with pytest.raises(ValidationDomainError) as exc:
        execute_tool(
            "execute_raw_sql",
            {"query": "SELECT * FROM users"},
            repo=repo,
            actor=officer_a,
            authorized_case_id=case_a,
        )
    assert exc.value.code == "AI_TOOL_NOT_ALLOWED"

    # Even if raw_args tries to pivot to case_b, execute_tool forces case_a
    res = execute_tool(
        "get_top_contacts",
        {"case_id": case_b, "limit": 3},
        repo=repo,
        actor=officer_a,
        authorized_case_id=case_a,
    )
    assert res.result["case_id"] == str(case_a)


def test_ollama_offline_fallback_returns_verified_deterministic_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Refused", request=request)

    offline_ollama = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        model="llama3.1:8b",
        client=httpx.Client(
            base_url="http://127.0.0.1:11434",
            transport=httpx.MockTransport(_refused),
            trust_env=False,
        ),
    )
    client, _, _, _, _, _, case_a, _, _, _ = _build_env(
        tmp_path, monkeypatch, provider=offline_ollama
    )
    resp = client.post(
        "/api/ai/chat",
        json={"case_id": str(case_a), "message": "Show me the top five contacts"},
    )
    assert resp.status_code == 200
    body = resp.json()["data"]
    assert body["llm_available"] is False
    assert body["grounding_status"] == "verified"
    assert "+91-55500-00999" in body["answer"]


def test_summary_versioned_plan_revision_and_pdf_docx_reports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, repo, _, _, _, _, case_a, _, _, _ = _build_env(tmp_path, monkeypatch)

    # 1. Structured case summary
    s_resp = client.post(f"/api/ai/cases/{case_a}/summary")
    assert s_resp.status_code == 201
    summary = s_resp.json()["data"]
    assert summary["verified_facts"]
    assert summary["important_evidence"]
    assert summary["identified_patterns"]
    assert summary["possible_leads"]
    assert summary["missing_information"]
    assert summary["unverified_assumptions"]

    # 2. Initial investigation plan (v1)
    p1_resp = client.post(f"/api/ai/cases/{case_a}/plans", json={})
    assert p1_resp.status_code == 201
    p1 = p1_resp.json()["data"]
    assert p1["version"] == 1
    assert p1["status"] == "active"
    first_step = p1["steps"][0]
    assert first_step["status"] == "Proposed"

    # 3. Officer approves step 1
    dec = client.post(
        f"/api/ai/plans/{p1['id']}/steps/{first_step['id']}/decision",
        json={"status": "Approved", "officer_decision": "Approved for telecom requisition."},
    )
    assert dec.status_code == 200
    assert dec.json()["data"]["status"] == "Approved"

    # 4. New evidence arrives (CAF file) -> revise plan -> Version 2
    caf_file_id = uuid4()
    caf_sha = hashlib.sha256(b"new-caf").hexdigest()
    repo.add_evidence_file(
        case_a,
        {
            "evidence_id": str(caf_file_id),
            "original_filename": "caf_new.pdf",
            "evidence_category": "caf_pdf",
            "processing_status": "success",
            "extracted_record_count": 1,
            "file_hash_sha256": caf_sha,
        },
    )
    repo.add_normalized_record(
        case_a,
        {
            "id": str(uuid4()),
            "case_id": str(case_a),
            "evidence_record_id": str(caf_file_id),
            "record_type": "caf_record",
            "source_file": "caf_new.pdf",
            "source_sheet": None,
            "source_page": 1,
            "source_row": 1,
            "source_sha256": caf_sha,
            "record_hash_sha256": hashlib.sha256(b"caf-rec-1").hexdigest(),
            "event_timestamp": None,
            "payload": {
                "subscriber_information": {"subscriber_name": "Test Sub"},
                "connection_information": {"allotted_mobile_number": "+91-55500-00999"},
            },
            "is_valid": True,
        },
    )

    p2_resp = client.post(
        f"/api/ai/cases/{case_a}/plans/revise",
        json={"trigger_reason": "New CAF evidence imported."},
    )
    assert p2_resp.status_code == 201
    p2 = p2_resp.json()["data"]
    assert p2["version"] == 2
    assert p2["parent_plan_id"] == p1["id"]
    assert p2["status"] == "active"

    # Earlier plan version is preserved (superseded, NOT deleted)
    plans_list = client.get(f"/api/ai/cases/{case_a}/plans").json()["data"]["plans"]
    assert len(plans_list) == 2
    assert {p["version"]: p["status"] for p in plans_list} == {1: "superseded", 2: "active"}

    # Officer-approved step was preserved untouched in v2!
    preserved = [s for s in p2["steps"] if s["title"] == first_step["title"]]
    assert preserved and preserved[0]["status"] == "Approved"
    assert any(ch["change_type"] == "preserved_approval" for ch in p2["changes"])

    # 5. Generate & download PDF + DOCX reports
    pdf_meta = client.post(
        f"/api/ai/cases/{case_a}/documents",
        json={"document_type": "progress_report", "format": "pdf"},
    )
    assert pdf_meta.status_code == 201, pdf_meta.text
    pdf_id = pdf_meta.json()["data"]["id"]
    pdf_bytes = client.get(f"/api/ai/documents/{pdf_id}/download").content
    assert pdf_bytes.startswith(b"%PDF-")

    docx_meta = client.post(
        f"/api/ai/cases/{case_a}/documents",
        json={"document_type": "investigation_plan", "format": "docx"},
    )
    assert docx_meta.status_code == 201, docx_meta.text
    docx_id = docx_meta.json()["data"]["id"]
    docx_bytes = client.get(f"/api/ai/documents/{docx_id}/download").content
    assert docx_bytes.startswith(b"PK")  # DOCX zip magic bytes


def test_view_only_officer_cannot_mutate_plans_summaries_or_documents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, repo, state, officer_a, _, _, case_a, _, _, _ = _build_env(
        tmp_path, monkeypatch
    )
    # Officer A creates plan v1 and a PDF document
    plan_a = client.post(f"/api/ai/cases/{case_a}/plans", json={}).json()["data"]
    step_a = plan_a["steps"][0]["id"]
    doc_a = client.post(
        f"/api/ai/cases/{case_a}/documents",
        json={"document_type": "case_summary", "format": "pdf"},
    ).json()["data"]

    # Grant VIEW-ONLY access to a third officer
    viewer = _make_user("officer_viewer", "officer")
    repo.grant_access(case_a, viewer.id, permission="view")
    state["actor"] = viewer

    # Read operations and interactive chat succeed with view permission
    assert client.post("/api/ai/chat", json={"case_id": str(case_a), "message": "Top 5 contacts"}).status_code == 200
    assert client.get(f"/api/ai/cases/{case_a}/sessions").status_code == 200
    assert client.get(f"/api/ai/cases/{case_a}/summaries").status_code == 200
    assert client.get(f"/api/ai/cases/{case_a}/plans").status_code == 200
    assert client.get(f"/api/ai/cases/{case_a}/plans/{plan_a['id']}").status_code == 200
    assert client.get(f"/api/ai/cases/{case_a}/documents").status_code == 200
    assert client.get(f"/api/ai/documents/{doc_a['id']}/download").status_code == 200

    # Persistent write/mutation operations MUST return 403 FORBIDDEN
    assert client.post(f"/api/ai/cases/{case_a}/summary").status_code == 403
    assert client.post(f"/api/ai/cases/{case_a}/plans", json={}).status_code == 403
    assert client.post(f"/api/ai/cases/{case_a}/plans/revise", json={}).status_code == 403
    assert (
        client.post(
            f"/api/ai/plans/{plan_a['id']}/steps/{step_a}/decision",
            json={"status": "Approved", "officer_decision": "Attempt by viewer"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/ai/cases/{case_a}/documents",
            json={"document_type": "case_summary", "format": "pdf"},
        ).status_code
        == 403
    )


def test_ai_provider_mock_mode_health_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AI_PROVIDER", "mock")
    get_settings.cache_clear()
    try:
        app = FastAPI()
        register_exception_handlers(app)
        app.include_router(ai_router)
        client = TestClient(app)
        resp = client.get("/api/ai/health")
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["provider"] == "mock"
        assert data["reachable"] is True
        assert data["model_available"] is True
        assert data["status"] == "healthy"
    finally:
        get_settings.cache_clear()


def test_main_app_registers_all_ai_mvp_routes() -> None:
    from app.main import create_app

    app = create_app()
    paths = set(app.openapi()["paths"].keys())
    expected = {
        "/api/ai/health",
        "/api/ai/chat",
        "/api/ai/cases/{case_id}/sessions",
        "/api/ai/sessions/{session_id}/messages",
        "/api/ai/cases/{case_id}/summary",
        "/api/ai/cases/{case_id}/summaries",
        "/api/ai/cases/{case_id}/plans",
        "/api/ai/cases/{case_id}/plans/revise",
        "/api/ai/cases/{case_id}/plans/{plan_id}",
        "/api/ai/plans/{plan_id}/steps/{step_id}/decision",
        "/api/ai/cases/{case_id}/documents",
        "/api/ai/documents/{document_id}/download",
    }
    assert expected.issubset(paths)
