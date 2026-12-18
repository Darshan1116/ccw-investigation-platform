"""Case management, access control, folder assignment, and history routes."""

from uuid import UUID

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.audit.schemas import AuditEventOut
from app.audit.service import list_case_history
from app.auth.dependencies import get_current_user, require_case_access, require_role
from app.cases.models import Case
from app.cases.schemas import (
    CaseAccessGrantRequest,
    CaseAccessOut,
    CaseCreateRequest,
    CaseFolderAssignRequest,
    CaseFolderOut,
    CaseReopenRequest,
    CaseUpdateRequest,
)
from app.cases.service import (
    assign_case_folder,
    create_case,
    grant_case_access,
    list_cases_for_user,
    reopen_case,
    serialize_case,
    update_case,
)
from app.core.db import get_db
from app.core.response import ok
from app.users.models import User

router = APIRouter(prefix="/api/cases", tags=["cases"])


@router.post("", status_code=status.HTTP_201_CREATED)
def create_case_endpoint(
    payload: CaseCreateRequest,
    actor: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Create a new investigation case."""
    case = create_case(db, payload=payload, actor=actor)
    return ok(serialize_case(db, case))


@router.get("")
def list_cases_endpoint(
    actor: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """List cases accessible to the authenticated user."""
    cases = list_cases_for_user(db, actor=actor)
    return ok({"cases": [serialize_case(db, c) for c in cases]})


@router.get("/{case_id}")
def get_case_endpoint(
    case: Case = Depends(require_case_access("view")),
    db: Session = Depends(get_db),
) -> dict:
    """Retrieve a single case (requires view access or admin)."""
    return ok(serialize_case(db, case))


@router.patch("/{case_id}")
def update_case_endpoint(
    payload: CaseUpdateRequest,
    case: Case = Depends(require_case_access("edit")),
    actor: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Update case details or transition status (requires edit access or admin)."""
    updated = update_case(
        db,
        case=case,
        payload=payload,
        actor=actor,
        source_reference=f"PATCH /api/cases/{case.id}",
    )
    return ok(serialize_case(db, updated))


@router.post("/{case_id}/reopen")
def reopen_case_endpoint(
    payload: CaseReopenRequest,
    case: Case = Depends(require_case_access("edit")),
    actor: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Reopen a closed case with a mandatory reason."""
    reopened = reopen_case(
        db,
        case=case,
        reason=payload.reason,
        actor=actor,
        source_reference=f"POST /api/cases/{case.id}/reopen",
    )
    return ok(serialize_case(db, reopened))


@router.post("/{case_id}/access")
def grant_case_access_endpoint(
    case_id: UUID,
    payload: CaseAccessGrantRequest,
    actor: User = Depends(require_role("admin")),
    db: Session = Depends(get_db),
) -> dict:
    """Grant or update explicit case access for an officer (admin only)."""
    access = grant_case_access(
        db,
        case_id=case_id,
        payload=payload,
        actor=actor,
        source_reference=f"POST /api/cases/{case_id}/access",
    )
    return ok(CaseAccessOut.model_validate(access).model_dump())


@router.post("/{case_id}/folder")
def assign_case_folder_endpoint(
    payload: CaseFolderAssignRequest,
    case: Case = Depends(require_case_access("edit")),
    actor: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Assign an evidence folder inside EVIDENCE_ROOTS to a case."""
    folder = assign_case_folder(
        db,
        case=case,
        payload=payload,
        actor=actor,
        source_reference=f"POST /api/cases/{case.id}/folder",
    )
    return ok(CaseFolderOut.model_validate(folder).model_dump())


@router.get("/{case_id}/history")
def get_case_history_endpoint(
    case: Case = Depends(require_case_access("view")),
    db: Session = Depends(get_db),
) -> dict:
    """Return chronological audit events for the specified case."""
    events = list_case_history(db, case.id)
    return ok(
        {
            "case_id": str(case.id),
            "events": [AuditEventOut.model_validate(e).model_dump() for e in events],
            "total": len(events),
        }
    )
