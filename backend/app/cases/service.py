"""Case management, status transition, access grant, and folder assignment service."""

from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.audit.service import log_event
from app.cases.models import Case, CaseAccess, CaseFolder
from app.cases.schemas import (
    CaseAccessGrantRequest,
    CaseCreateRequest,
    CaseFolderAssignRequest,
    CaseOut,
    CaseUpdateRequest,
)
from app.core.errors import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationDomainError,
)
from app.core.security import utc_now
from app.integrity.paths import validate_folder_in_evidence_roots
from app.users.models import User

_ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "open": {"under_review", "closed"},
    "under_review": {"open", "closed"},
    "closed": {"reopened"},
    "reopened": {"under_review", "closed"},
}


def serialize_case(db: Session, case: Case) -> dict:
    """Serialize a Case ORM object including its optional CaseFolder."""
    folder = db.execute(
        select(CaseFolder).where(CaseFolder.case_id == case.id)
    ).scalar_one_or_none()
    out = CaseOut.model_validate(case)
    if folder is not None:
        from app.cases.schemas import CaseFolderOut

        out.folder = CaseFolderOut.model_validate(folder)
    return out.model_dump()


def create_case(
    db: Session,
    *,
    payload: CaseCreateRequest,
    actor: User,
    source_reference: str = "POST /api/cases",
) -> Case:
    """Create a new case in 'open' status and record a CASE_CREATED audit event."""
    existing = db.execute(
        select(Case).where(Case.crime_number == payload.crime_number.strip())
    ).scalar_one_or_none()
    if existing is not None:
        raise ConflictError(
            code="CRIME_NUMBER_EXISTS",
            message="A case with this crime_number already exists.",
        )

    now = utc_now()
    case = Case(
        crime_number=payload.crime_number.strip(),
        crime_date=payload.crime_date,
        police_station=payload.police_station.strip(),
        district=payload.district.strip(),
        description=payload.description.strip(),
        status="open",
        created_by=actor.id,
        created_at=now,
        updated_at=now,
    )
    db.add(case)
    db.flush()

    log_event(
        db,
        user_id=actor.id,
        case_id=case.id,
        event_type="CASE_CREATED",
        details={
            "crime_number": case.crime_number,
            "police_station": case.police_station,
            "district": case.district,
            "status": case.status,
        },
        source_reference=source_reference,
    )
    db.commit()
    db.refresh(case)
    return case


def list_cases_for_user(db: Session, *, actor: User) -> list[Case]:
    """List cases visible to the user (all for admin; own or granted for officer)."""
    stmt = select(Case)
    if actor.role != "admin":
        granted_case_ids = select(CaseAccess.case_id).where(
            CaseAccess.user_id == actor.id
        )
        stmt = stmt.where(
            or_(
                Case.created_by == actor.id,
                Case.id.in_(granted_case_ids),
            )
        )
    return list(db.execute(stmt.order_by(Case.created_at.desc())).scalars().all())


def update_case(
    db: Session,
    *,
    case: Case,
    payload: CaseUpdateRequest,
    actor: User,
    source_reference: str,
) -> Case:
    """Update allowed case fields and validate status transitions."""
    changes: dict[str, dict[str, object]] = {}

    if payload.status is not None and payload.status != case.status:
        allowed_targets = _ALLOWED_TRANSITIONS.get(case.status, set())
        if payload.status not in allowed_targets:
            raise ValidationDomainError(
                code="INVALID_STATE_TRANSITION",
                message=f"Cannot transition case status from '{case.status}' to '{payload.status}'.",
            )
        if case.status == "closed" and payload.status == "reopened":
            if not payload.reason or not payload.reason.strip():
                raise ValidationDomainError(
                    code="VALIDATION_ERROR",
                    message="A mandatory reason is required to reopen a closed case.",
                )
        changes["status"] = {"from": case.status, "to": payload.status}
        case.status = payload.status

    if payload.crime_date is not None and payload.crime_date != case.crime_date:
        changes["crime_date"] = {
            "from": case.crime_date.isoformat(),
            "to": payload.crime_date.isoformat(),
        }
        case.crime_date = payload.crime_date

    if (
        payload.police_station is not None
        and payload.police_station.strip() != case.police_station
    ):
        changes["police_station"] = {
            "from": case.police_station,
            "to": payload.police_station.strip(),
        }
        case.police_station = payload.police_station.strip()

    if payload.district is not None and payload.district.strip() != case.district:
        changes["district"] = {
            "from": case.district,
            "to": payload.district.strip(),
        }
        case.district = payload.district.strip()

    if (
        payload.description is not None
        and payload.description.strip() != case.description
    ):
        changes["description"] = {
            "from": case.description,
            "to": payload.description.strip(),
        }
        case.description = payload.description.strip()

    if not changes:
        raise ValidationDomainError(
            code="VALIDATION_ERROR",
            message="No valid field changes were provided.",
        )

    case.updated_at = utc_now()
    details: dict[str, object] = {"changes": changes}
    if payload.reason:
        details["reason"] = payload.reason.strip()

    log_event(
        db,
        user_id=actor.id,
        case_id=case.id,
        event_type="CASE_UPDATED",
        details=details,
        source_reference=source_reference,
    )
    db.commit()
    db.refresh(case)
    return case


def reopen_case(
    db: Session,
    *,
    case: Case,
    reason: str,
    actor: User,
    source_reference: str,
) -> Case:
    """Reopen a closed case with a mandatory audit reason."""
    clean_reason = reason.strip()
    if len(clean_reason) < 3:
        raise ValidationDomainError(
            code="VALIDATION_ERROR",
            message="A reason of at least 3 characters is required to reopen a case.",
        )

    if case.status != "closed":
        raise ValidationDomainError(
            code="INVALID_STATE_TRANSITION",
            message=f"Only 'closed' cases can be reopened (current status: '{case.status}').",
        )

    case.status = "reopened"
    case.updated_at = utc_now()

    log_event(
        db,
        user_id=actor.id,
        case_id=case.id,
        event_type="CASE_REOPENED",
        details={
            "previous_status": "closed",
            "new_status": "reopened",
            "reason": clean_reason,
        },
        source_reference=source_reference,
    )
    db.commit()
    db.refresh(case)
    return case


def grant_case_access(
    db: Session,
    *,
    case_id: UUID,
    payload: CaseAccessGrantRequest,
    actor: User,
    source_reference: str,
) -> CaseAccess:
    """Grant or update explicit view/edit access for a user on a case (admin only)."""
    case = db.execute(select(Case).where(Case.id == case_id)).scalar_one_or_none()
    if case is None:
        raise NotFoundError(code="CASE_NOT_FOUND", message="Case not found.")

    target_user = db.execute(
        select(User).where(User.id == payload.user_id)
    ).scalar_one_or_none()
    if target_user is None:
        raise NotFoundError(code="USER_NOT_FOUND", message="Target user not found.")

    existing = db.execute(
        select(CaseAccess).where(
            CaseAccess.case_id == case_id,
            CaseAccess.user_id == payload.user_id,
        )
    ).scalar_one_or_none()

    previous_permission = existing.permission if existing else None
    if existing is None:
        access = CaseAccess(
            case_id=case_id,
            user_id=payload.user_id,
            permission=payload.permission,
            created_at=utc_now(),
        )
        db.add(access)
    else:
        existing.permission = payload.permission
        access = existing

    db.flush()

    log_event(
        db,
        user_id=actor.id,
        case_id=case_id,
        event_type="CASE_ACCESS_GRANTED",
        details={
            "target_user_id": str(payload.user_id),
            "target_username": target_user.username,
            "previous_permission": previous_permission,
            "permission": payload.permission,
        },
        source_reference=source_reference,
    )
    db.commit()
    db.refresh(access)
    return access


def assign_case_folder(
    db: Session,
    *,
    case: Case,
    payload: CaseFolderAssignRequest,
    actor: User,
    source_reference: str,
) -> CaseFolder:
    """Assign an evidence folder inside EVIDENCE_ROOTS to a case (one per case).

    Changing an already-assigned folder requires the 'admin' role and a mandatory reason.
    """
    existing = db.execute(
        select(CaseFolder).where(CaseFolder.case_id == case.id)
    ).scalar_one_or_none()

    if existing is not None:
        if actor.role != "admin":
            log_event(
                db,
                user_id=actor.id,
                case_id=case.id,
                event_type="PERMISSION_DENIED",
                details={
                    "reason": "non_admin_folder_change_attempt",
                    "existing_folder": existing.folder_path,
                },
                source_reference=source_reference,
                commit=True,
            )
            raise ForbiddenError(
                "Only an admin can change an already-assigned case folder."
            )
        if not payload.reason or len(payload.reason.strip()) < 3:
            raise ValidationDomainError(
                code="VALIDATION_ERROR",
                message="A mandatory reason is required to change an assigned case folder.",
            )

    resolved_dir = validate_folder_in_evidence_roots(payload.folder_path)
    now = utc_now()

    if existing is None:
        folder = CaseFolder(
            case_id=case.id,
            folder_path=str(resolved_dir),
            assigned_by=actor.id,
            assigned_at=now,
        )
        db.add(folder)
        db.flush()
        log_event(
            db,
            user_id=actor.id,
            case_id=case.id,
            event_type="FOLDER_ASSIGNED",
            details={"folder_path": folder.folder_path},
            source_reference=source_reference,
        )
    else:
        previous_path = existing.folder_path
        existing.folder_path = str(resolved_dir)
        existing.assigned_by = actor.id
        existing.assigned_at = now
        folder = existing
        db.flush()
        log_event(
            db,
            user_id=actor.id,
            case_id=case.id,
            event_type="FOLDER_REASSIGNED",
            details={
                "previous_folder_path": previous_path,
                "new_folder_path": folder.folder_path,
                "reason": payload.reason.strip(),
            },
            source_reference=source_reference,
        )

    db.commit()
    db.refresh(folder)
    return folder
