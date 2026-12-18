"""User management service."""

from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.audit.service import log_event
from app.auth.models import UserSession
from app.core.errors import ConflictError, NotFoundError, ValidationDomainError
from app.core.security import hash_password
from app.users.models import User
from app.users.schemas import UserCreateRequest, UserUpdateRequest


def create_user(
    db: Session,
    *,
    payload: UserCreateRequest,
    actor: User,
    source_reference: str = "POST /api/users",
) -> User:
    """Create a new user with an Argon2id-hashed password and audit the creation."""
    existing = db.execute(
        select(User).where(User.username == payload.username)
    ).scalar_one_or_none()
    if existing is not None:
        raise ConflictError(
            code="USERNAME_EXISTS",
            message="Username already exists.",
        )

    user = User(
        username=payload.username,
        password_hash=hash_password(payload.password),
        role=payload.role,
        is_active=payload.is_active,
    )
    db.add(user)
    db.flush()

    log_event(
        db,
        user_id=actor.id,
        case_id=None,
        event_type="USER_CREATED",
        details={
            "target_user_id": str(user.id),
            "target_username": user.username,
            "role": user.role,
            "is_active": user.is_active,
        },
        source_reference=source_reference,
    )
    db.commit()
    db.refresh(user)
    return user


def list_users(db: Session) -> list[User]:
    """Return all users ordered by creation time."""
    return list(
        db.execute(select(User).order_by(User.created_at.asc())).scalars().all()
    )


def update_user(
    db: Session,
    *,
    target_user_id: UUID,
    payload: UserUpdateRequest,
    actor: User,
    source_reference: str = "PATCH /api/users/{id}",
) -> User:
    """Update a user's role or active status and record an audit event."""
    if payload.role is None and payload.is_active is None:
        raise ValidationDomainError(
            code="VALIDATION_ERROR",
            message="At least one of 'role' or 'is_active' must be provided.",
        )

    target = db.execute(
        select(User).where(User.id == target_user_id)
    ).scalar_one_or_none()
    if target is None:
        raise NotFoundError(code="USER_NOT_FOUND", message="User not found.")

    changes: dict[str, dict[str, object]] = {}
    if payload.role is not None and payload.role != target.role:
        changes["role"] = {"from": target.role, "to": payload.role}
        target.role = payload.role

    if payload.is_active is not None and payload.is_active != target.is_active:
        changes["is_active"] = {"from": target.is_active, "to": payload.is_active}
        target.is_active = payload.is_active
        if not payload.is_active:
            # Revoke active sessions immediately on deactivation.
            db.execute(
                update(UserSession)
                .where(UserSession.user_id == target.id, UserSession.revoked.is_(False))
                .values(revoked=True)
            )

    log_event(
        db,
        user_id=actor.id,
        case_id=None,
        event_type="USER_UPDATED",
        details={
            "target_user_id": str(target.id),
            "target_username": target.username,
            "changes": changes,
        },
        source_reference=source_reference,
    )
    db.commit()
    db.refresh(target)
    return target
