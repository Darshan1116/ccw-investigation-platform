"""FastAPI router for Member 3 — AI Intelligence Module (Milestones 1–4).

All endpoints return the platform's standard `ok()` / `AppError` envelope and
enforce existing authentication and case-level authorization.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.ai.chat_service import process_chat_message
from app.ai.document_service import generate_case_document
from app.ai.planner_service import (
    create_initial_plan,
    generate_case_summary,
    record_step_decision,
    revise_plan_for_new_evidence,
)
from app.ai.repository import AIRepository, PostgresAIRepository
from app.ai.runtime import BaseLLMProvider, get_llm_provider
from app.ai.schemas import (
    ChatRequest,
    DocumentGenerateRequest,
    PlanCreateRequest,
    PlanReviseRequest,
    PlanStepDecisionRequest,
)
from app.core.config import get_settings
from app.core.errors import ForbiddenError, NotFoundError
from app.shared import get_current_user, get_db, log_event, ok
from app.users.models import User

router = APIRouter(prefix="/api/ai", tags=["ai"])

CaseAccessFn = Callable[[UUID, User, Literal["view", "edit"], str], None]


def get_ai_repository(db: Session = Depends(get_db)) -> AIRepository:
    """Return the PostgreSQL-backed AI repository for the current request."""
    return PostgresAIRepository(db)


def _pg_verify_case_access(
    db: Session,
    actor: User,
    case_id: UUID,
    permission: Literal["view", "edit"],
    source_ref: str,
) -> None:
    """Enforce case-level access using Member 1's `Case` and `CaseAccess` tables."""
    from sqlalchemy import select

    from app.cases.models import Case, CaseAccess

    case = db.execute(select(Case).where(Case.id == case_id)).scalar_one_or_none()
    if case is None:
        raise NotFoundError(code="CASE_NOT_FOUND", message="Case not found.")
    if actor.role == "admin" or case.created_by == actor.id:
        return
    access = db.execute(
        select(CaseAccess).where(
            CaseAccess.case_id == case_id,
            CaseAccess.user_id == actor.id,
        )
    ).scalar_one_or_none()
    allowed = access is not None and (
        (permission == "view" and access.permission in ("view", "edit"))
        or (permission == "edit" and access.permission == "edit")
    )
    if not allowed:
        log_event(
            db,
            user_id=actor.id,
            case_id=case_id,
            event_type="PERMISSION_DENIED",
            details={"required_permission": permission, "source": source_ref},
            source_reference=source_ref,
            commit=True,
        )
        raise ForbiddenError("You do not have permission to access this case.")


def get_case_access_checker(db: Session = Depends(get_db)) -> CaseAccessFn:
    """FastAPI dependency returning a case-authorization verifier."""

    def _checker(
        case_id: UUID,
        actor: User,
        permission: Literal["view", "edit"],
        source_ref: str,
    ) -> None:
        _pg_verify_case_access(db, actor, case_id, permission, source_ref)

    return _checker


# ==============================================================================
# 1. Local AI Runtime Health (Phase 1)
# ==============================================================================


@router.get("/health")
def ai_health_check(
    provider: BaseLLMProvider = Depends(get_llm_provider),
) -> dict:
    """Check local AI runtime reachability and configured model availability."""
    health = provider.health_check()
    return ok(health.model_dump())


# ==============================================================================
# 2. Case-Specific AI Chat & History (Milestones 2 & 4)
# ==============================================================================


@router.post("/chat")
def ai_chat_endpoint(
    payload: ChatRequest,
    actor: User = Depends(get_current_user),
    repo: AIRepository = Depends(get_ai_repository),
    provider: BaseLLMProvider = Depends(get_llm_provider),
    verify_access: CaseAccessFn = Depends(get_case_access_checker),
) -> dict:
    """Evidence-grounded, case-isolated AI investigation chat."""
    verify_access(payload.case_id, actor, "view", "POST /api/ai/chat")
    resp = process_chat_message(
        case_id=payload.case_id,
        actor=actor,
        message=payload.message,
        language=payload.language,
        session_id=payload.session_id,
        repo=repo,
        provider=provider,
    )
    return ok(resp.model_dump())


@router.get("/cases/{case_id}/sessions")
def list_case_chat_sessions_endpoint(
    case_id: UUID,
    actor: User = Depends(get_current_user),
    repo: AIRepository = Depends(get_ai_repository),
    verify_access: CaseAccessFn = Depends(get_case_access_checker),
) -> dict:
    """List AI chat sessions belonging to an authorized case."""
    verify_access(case_id, actor, "view", f"GET /api/ai/cases/{case_id}/sessions")
    sessions = repo.list_chat_sessions(case_id)
    return ok({"case_id": str(case_id), "total": len(sessions), "sessions": sessions})


@router.get("/sessions/{session_id}/messages")
def list_session_messages_endpoint(
    session_id: UUID,
    actor: User = Depends(get_current_user),
    repo: AIRepository = Depends(get_ai_repository),
    verify_access: CaseAccessFn = Depends(get_case_access_checker),
) -> dict:
    """Return chronological messages for an authorized chat session."""
    session = repo.get_chat_session(session_id)
    if session is None:
        raise NotFoundError(code="SESSION_NOT_FOUND", message="Chat session not found.")
    verify_access(
        UUID(session["case_id"]),
        actor,
        "view",
        f"GET /api/ai/sessions/{session_id}/messages",
    )
    messages = repo.list_chat_messages(session_id)
    return ok(
        {
            "session_id": str(session_id),
            "case_id": session["case_id"],
            "total": len(messages),
            "messages": messages,
        }
    )


# ==============================================================================
# 3. Case Summarization (Milestone 3)
# ==============================================================================


@router.post("/cases/{case_id}/summary", status_code=status.HTTP_201_CREATED)
def create_case_summary_endpoint(
    case_id: UUID,
    actor: User = Depends(get_current_user),
    repo: AIRepository = Depends(get_ai_repository),
    verify_access: CaseAccessFn = Depends(get_case_access_checker),
) -> dict:
    """Generate and persist a structured, evidence-grounded case summary (edit access required)."""
    verify_access(case_id, actor, "edit", f"POST /api/ai/cases/{case_id}/summary")
    summary = generate_case_summary(case_id=case_id, actor=actor, repo=repo)
    return ok(summary.model_dump())


@router.get("/cases/{case_id}/summaries")
def list_case_summaries_endpoint(
    case_id: UUID,
    actor: User = Depends(get_current_user),
    repo: AIRepository = Depends(get_ai_repository),
    verify_access: CaseAccessFn = Depends(get_case_access_checker),
) -> dict:
    """List saved summaries for an authorized case."""
    verify_access(case_id, actor, "view", f"GET /api/ai/cases/{case_id}/summaries")
    items = repo.list_summaries(case_id)
    return ok({"case_id": str(case_id), "total": len(items), "summaries": items})


# ==============================================================================
# 4. Investigation Planner, Dynamic Revision & Officer Decisions (Milestone 3)
# ==============================================================================


@router.post("/cases/{case_id}/plans", status_code=status.HTTP_201_CREATED)
def create_plan_endpoint(
    case_id: UUID,
    payload: PlanCreateRequest,
    actor: User = Depends(get_current_user),
    repo: AIRepository = Depends(get_ai_repository),
    verify_access: CaseAccessFn = Depends(get_case_access_checker),
) -> dict:
    """Generate an initial or new versioned investigation plan (edit access required)."""
    verify_access(case_id, actor, "edit", f"POST /api/ai/cases/{case_id}/plans")
    plan = create_initial_plan(
        case_id=case_id,
        actor=actor,
        trigger_reason=payload.trigger_reason,
        repo=repo,
    )
    return ok(plan.model_dump())


@router.post("/cases/{case_id}/plans/revise", status_code=status.HTTP_201_CREATED)
def revise_plan_endpoint(
    case_id: UUID,
    payload: PlanReviseRequest,
    actor: User = Depends(get_current_user),
    repo: AIRepository = Depends(get_ai_repository),
    verify_access: CaseAccessFn = Depends(get_case_access_checker),
) -> dict:
    """Reassess case evidence and create Version N+1 preserving earlier plans and approvals (edit access required)."""
    verify_access(case_id, actor, "edit", f"POST /api/ai/cases/{case_id}/plans/revise")
    plan = revise_plan_for_new_evidence(
        case_id=case_id,
        actor=actor,
        trigger_reason=payload.trigger_reason,
        repo=repo,
    )
    return ok(plan.model_dump())


@router.get("/cases/{case_id}/plans")
def list_plans_endpoint(
    case_id: UUID,
    actor: User = Depends(get_current_user),
    repo: AIRepository = Depends(get_ai_repository),
    verify_access: CaseAccessFn = Depends(get_case_access_checker),
) -> dict:
    """List all investigation plan versions (newest first) for an authorized case."""
    verify_access(case_id, actor, "view", f"GET /api/ai/cases/{case_id}/plans")
    plans = repo.list_plans(case_id)
    return ok({"case_id": str(case_id), "total": len(plans), "plans": plans})


@router.get("/cases/{case_id}/plans/{plan_id}")
def get_plan_endpoint(
    case_id: UUID,
    plan_id: UUID,
    actor: User = Depends(get_current_user),
    repo: AIRepository = Depends(get_ai_repository),
    verify_access: CaseAccessFn = Depends(get_case_access_checker),
) -> dict:
    """Retrieve a specific investigation plan version belonging to `case_id`."""
    verify_access(case_id, actor, "view", f"GET /api/ai/cases/{case_id}/plans/{plan_id}")
    plan = repo.get_plan(plan_id)
    if plan is None:
        raise NotFoundError(code="PLAN_NOT_FOUND", message="Investigation plan not found.")
    if plan["case_id"] != str(case_id):
        raise ForbiddenError("Investigation plan does not belong to this case.")
    return ok(plan)


@router.post("/plans/{plan_id}/steps/{step_id}/decision")
def decide_plan_step_endpoint(
    plan_id: UUID,
    step_id: UUID,
    payload: PlanStepDecisionRequest,
    actor: User = Depends(get_current_user),
    repo: AIRepository = Depends(get_ai_repository),
    verify_access: CaseAccessFn = Depends(get_case_access_checker),
) -> dict:
    """Approve, reject, or mark completed an investigation plan step (edit access required)."""
    plan = repo.get_plan(plan_id)
    if plan is None:
        raise NotFoundError(code="PLAN_NOT_FOUND", message="Investigation plan not found.")
    verify_access(
        UUID(plan["case_id"]),
        actor,
        "edit",
        f"POST /api/ai/plans/{plan_id}/steps/{step_id}/decision",
    )
    updated = record_step_decision(
        plan_id=plan_id,
        step_id=step_id,
        actor=actor,
        decision=payload,
        repo=repo,
    )
    return ok(updated.model_dump())


# ==============================================================================
# 5. PDF / DOCX Report Generation & Secure Download (Milestone 3)
# ==============================================================================


@router.post("/cases/{case_id}/documents", status_code=status.HTTP_201_CREATED)
def generate_document_endpoint(
    case_id: UUID,
    payload: DocumentGenerateRequest,
    actor: User = Depends(get_current_user),
    repo: AIRepository = Depends(get_ai_repository),
    verify_access: CaseAccessFn = Depends(get_case_access_checker),
) -> dict:
    """Generate a PDF or DOCX investigation-support report with source citations (edit access required)."""
    verify_access(case_id, actor, "edit", f"POST /api/ai/cases/{case_id}/documents")
    doc = generate_case_document(
        case_id=case_id,
        actor=actor,
        document_type=payload.document_type,
        doc_format=payload.format,
        repo=repo,
    )
    return ok(doc.model_dump())


@router.get("/cases/{case_id}/documents")
def list_documents_endpoint(
    case_id: UUID,
    actor: User = Depends(get_current_user),
    repo: AIRepository = Depends(get_ai_repository),
    verify_access: CaseAccessFn = Depends(get_case_access_checker),
) -> dict:
    """List generated reports for an authorized case."""
    verify_access(case_id, actor, "view", f"GET /api/ai/cases/{case_id}/documents")
    docs = repo.list_generated_documents(case_id)
    return ok({"case_id": str(case_id), "total": len(docs), "documents": docs})


@router.get("/documents/{document_id}/download")
def download_document_endpoint(
    document_id: UUID,
    actor: User = Depends(get_current_user),
    repo: AIRepository = Depends(get_ai_repository),
    verify_access: CaseAccessFn = Depends(get_case_access_checker),
):
    """Securely download a generated PDF or DOCX report after case access verification."""
    doc = repo.get_generated_document(document_id)
    if doc is None:
        raise NotFoundError(code="DOCUMENT_NOT_FOUND", message="Generated document not found.")
    verify_access(
        UUID(doc["case_id"]),
        actor,
        "view",
        f"GET /api/ai/documents/{document_id}/download",
    )
    root_dir = Path(get_settings().ai_documents_dir).resolve(strict=False)
    target = Path(doc["storage_path"]).resolve(strict=False)
    if not target.is_relative_to(root_dir) or not target.is_file():
        raise NotFoundError(code="DOCUMENT_FILE_MISSING", message="Report file is unavailable.")
    media_type = (
        "application/pdf"
        if doc["format"] == "pdf"
        else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    return FileResponse(path=str(target), media_type=media_type, filename=doc["filename"])
