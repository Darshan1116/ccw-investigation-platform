"""FastAPI authentication and authorization dependencies."""

from collections.abc import Callable
from datetime import timedelta
from typing import Literal
from uuid import UUID

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit.service import log_event
from app.auth.models import UserSession
from app.cases.models import Case, CaseAccess
from app.core.config import get_settings
from app.core.db import get_db
from app.core.errors import AuthError, ForbiddenError, NotFoundError
from app.core.security import decode_access_token, utc_now
from app.users.models import User

_bearer_scheme = HTTPBearer(auto_error=False)


def get_current_session_and_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    db: Session = Depends(get_db),
) -> tuple[UserSession, User]:
    """Validate Bearer JWT, server-side session, inactivity timeout, and user state."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise AuthError(code="AUTH_INVALID", message="Missing bearer token.")

    try:
        payload = decode_access_token(credentials.credentials)
    except jwt.PyJWTError:
        raise AuthError(code="AUTH_INVALID", message="Invalid or expired token.")

    jti = payload.get("jti")
    sub = payload.get("sub")
    if not jti or not sub:
        raise AuthError(code="AUTH_INVALID", message="Malformed token payload.")

    session = db.execute(
        select(UserSession).where(UserSession.token_jti == jti)
    ).scalar_one_or_none()
    if session is None or session.revoked:
        raise AuthError(code="AUTH_INVALID", message="Session is invalid or revoked.")

    now = utc_now()
    if session.expires_at <= now:
        session.revoked = True
        db.commit()
        raise AuthError(code="SESSION_EXPIRED", message="Session has expired.")

    settings = get_settings()
    inactivity_limit = timedelta(minutes=settings.session_inactivity_minutes)
    if now - session.last_activity_at > inactivity_limit:
        session.revoked = True
        log_event(
            db,
            user_id=session.user_id,
            case_id=None,
            event_type="SESSION_EXPIRED",
            details={"session_id": str(session.id), "reason": "inactivity_timeout"},
            source_reference="auth.dependencies",
        )
        db.commit()
        raise AuthError(
            code="SESSION_EXPIRED",
            message="Session expired due to inactivity.",
        )

    user = db.execute(
        select(User).where(User.id == session.user_id)
    ).scalar_one_or_none()
    if user is None or not user.is_active:
        raise AuthError(code="AUTH_INVALID", message="User account is inactive.")

    if user.locked_until is not None and user.locked_until > now:
        raise AuthError(code="AUTH_INVALID", message="User account is locked.")

    session.last_activity_at = now
    db.commit()
    return session, user


def get_current_user(
    session_and_user: tuple[UserSession, User] = Depends(get_current_session_and_user),
) -> User:
    """Return the authenticated active User for the current request."""
    return session_and_user[1]


def require_role(required_role: str) -> Callable[..., User]:
    """Return a FastAPI dependency requiring the user to hold `required_role`."""

    def _role_checker(
        request: Request,
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> User:
        if current_user.role != required_role:
            log_event(
                db,
                user_id=current_user.id,
                case_id=None,
                event_type="PERMISSION_DENIED",
                details={
                    "required_role": required_role,
                    "actual_role": current_user.role,
                    "path": str(request.url.path),
                },
                source_reference=f"{request.method} {request.url.path}",
                commit=True,
            )
            raise ForbiddenError("Insufficient permissions for this operation.")
        return current_user

    return _role_checker


def require_case_access(
    permission: Literal["view", "edit"] = "view",
) -> Callable[..., Case]:
    """Return a FastAPI dependency enforcing case-level authorization."""

    def _case_access_checker(
        case_id: UUID,
        request: Request,
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> Case:
        case = db.execute(select(Case).where(Case.id == case_id)).scalar_one_or_none()
        if case is None:
            raise NotFoundError(code="CASE_NOT_FOUND", message="Case not found.")

        if current_user.role == "admin":
            return case

        if case.created_by == current_user.id:
            return case

        access = db.execute(
            select(CaseAccess).where(
                CaseAccess.case_id == case_id,
                CaseAccess.user_id == current_user.id,
            )
        ).scalar_one_or_none()

        allowed = False
        if access is not None:
            if permission == "view" and access.permission in ("view", "edit"):
                allowed = True
            elif permission == "edit" and access.permission == "edit":
                allowed = True

        if not allowed:
            log_event(
                db,
                user_id=current_user.id,
                case_id=case_id,
                event_type="PERMISSION_DENIED",
                details={
                    "required_permission": permission,
                    "path": str(request.url.path),
                },
                source_reference=f"{request.method} {request.url.path}",
                commit=True,
            )
            raise ForbiddenError("You do not have permission to access this case.")

        return case

    return _case_access_checker
