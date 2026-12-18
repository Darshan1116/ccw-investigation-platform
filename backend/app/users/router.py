"""Admin-only user management routes."""

from uuid import UUID

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.auth.dependencies import require_role
from app.core.db import get_db
from app.core.response import ok
from app.users.models import User
from app.users.schemas import UserCreateRequest, UserOut, UserUpdateRequest
from app.users.service import create_user, list_users, update_user

router = APIRouter(prefix="/api/users", tags=["users"])


@router.post("", status_code=status.HTTP_201_CREATED)
def create_user_endpoint(
    payload: UserCreateRequest,
    actor: User = Depends(require_role("admin")),
    db: Session = Depends(get_db),
) -> dict:
    """Create a new admin or officer account (admin only)."""
    user = create_user(db, payload=payload, actor=actor)
    return ok(UserOut.model_validate(user).model_dump())


@router.get("")
def list_users_endpoint(
    _: User = Depends(require_role("admin")),
    db: Session = Depends(get_db),
) -> dict:
    """List all user accounts (admin only)."""
    users = list_users(db)
    return ok({"users": [UserOut.model_validate(u).model_dump() for u in users]})


@router.patch("/{user_id}")
def update_user_endpoint(
    user_id: UUID,
    payload: UserUpdateRequest,
    actor: User = Depends(require_role("admin")),
    db: Session = Depends(get_db),
) -> dict:
    """Activate/deactivate a user or change role (admin only)."""
    user = update_user(
        db,
        target_user_id=user_id,
        payload=payload,
        actor=actor,
        source_reference=f"PATCH /api/users/{user_id}",
    )
    return ok(UserOut.model_validate(user).model_dump())
