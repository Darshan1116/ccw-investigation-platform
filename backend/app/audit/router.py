"""Admin-only audit query and hash-chain verification routes."""

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.audit.schemas import AuditEventOut, AuditListOut
from app.audit.service import list_audit_events
from app.audit.verify import verify_audit_chain
from app.auth.dependencies import require_role
from app.core.db import get_db
from app.core.response import ok
from app.users.models import User

router = APIRouter(prefix="/api/audit", tags=["audit"])


@router.get("")
def list_audit_endpoint(
    case_id: UUID | None = Query(default=None),
    user_id: UUID | None = Query(default=None),
    event_type: str | None = Query(default=None),
    from_date: datetime | None = Query(default=None),
    to_date: datetime | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _: User = Depends(require_role("admin")),
    db: Session = Depends(get_db),
) -> dict:
    """List filterable, paginated audit events (admin only)."""
    items, total = list_audit_events(
        db,
        case_id=case_id,
        user_id=user_id,
        event_type=event_type,
        from_date=from_date,
        to_date=to_date,
        limit=limit,
        offset=offset,
    )
    payload = AuditListOut(
        items=[AuditEventOut.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )
    return ok(payload.model_dump())


@router.get("/verify")
def verify_audit_endpoint(
    _: User = Depends(require_role("admin")),
    db: Session = Depends(get_db),
) -> dict:
    """Recompute and verify the entire audit hash chain (admin only)."""
    result = verify_audit_chain(db)
    return ok(result.model_dump())
