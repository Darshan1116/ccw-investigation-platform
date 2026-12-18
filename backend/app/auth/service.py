"""Authentication, lockout, and server-side session service."""

from datetime import timedelta
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit.service import log_event
from app.auth.models import UserSession
from app.core.config import get_settings
from app.core.errors import AuthError
from app.core.security import (
    create_access_token,
    hash_password,
    utc_now,
    verify_password,
)
from app.users.models import User

# Dummy Argon2id hash computed once at import time to equalize unknown-user timing.
_DUMMY_ARGON2_HASH = hash_password("dummy-timing-constant-password-do-not-use")


def authenticate_user(
    db: Session,
    *,
    username: str,
    password: str,
    source_reference: str = "POST /api/auth/login",
) -> tuple[User, str, UserSession]:
    """Authenticate username/password, enforce lockout, and issue JWT + session row."""
    settings = get_settings()
    now = utc_now()
    generic_msg = "Invalid username or password, or account temporarily locked."

    user = db.execute(
        select(User).where(User.username == username)
    ).scalar_one_or_none()

    if user is None:
        verify_password(_DUMMY_ARGON2_HASH, password)
        log_event(
            db,
            user_id=None,
            case_id=None,
            event_type="LOGIN_FAILED",
            details={"username": username, "reason": "invalid_credentials"},
            source_reference=source_reference,
            commit=True,
        )
        raise AuthError(code="AUTH_INVALID", message=generic_msg)

    if not user.is_active:
        log_event(
            db,
            user_id=user.id,
            case_id=None,
            event_type="LOGIN_FAILED",
            details={"username": username, "reason": "inactive_user"},
            source_reference=source_reference,
            commit=True,
        )
        raise AuthError(code="AUTH_INVALID", message=generic_msg)

    if user.locked_until is not None and user.locked_until > now:
        log_event(
            db,
            user_id=user.id,
            case_id=None,
            event_type="LOGIN_FAILED",
            details={
                "username": username,
                "reason": "account_locked",
                "locked_until": user.locked_until.isoformat(),
            },
            source_reference=source_reference,
            commit=True,
        )
        raise AuthError(code="AUTH_INVALID", message=generic_msg)

    if user.locked_until is not None and user.locked_until <= now:
        user.failed_attempts = 0
        user.locked_until = None

    if not verify_password(user.password_hash, password):
        user.failed_attempts += 1
        if user.failed_attempts >= settings.max_failed_login_attempts:
            user.locked_until = now + timedelta(minutes=settings.account_lock_minutes)
            log_event(
                db,
                user_id=user.id,
                case_id=None,
                event_type="ACCOUNT_LOCKED",
                details={
                    "username": username,
                    "failed_attempts": user.failed_attempts,
                    "locked_until": user.locked_until.isoformat(),
                },
                source_reference=source_reference,
                commit=True,
            )
        else:
            log_event(
                db,
                user_id=user.id,
                case_id=None,
                event_type="LOGIN_FAILED",
                details={
                    "username": username,
                    "failed_attempts": user.failed_attempts,
                    "reason": "bad_password",
                },
                source_reference=source_reference,
                commit=True,
            )
        raise AuthError(code="AUTH_INVALID", message=generic_msg)

    # Successful authentication
    user.failed_attempts = 0
    user.locked_until = None

    jti = uuid.uuid4().hex
    token, expires_at = create_access_token(
        user_id=user.id,
        role=user.role,
        jti=jti,
    )
    session = UserSession(
        user_id=user.id,
        token_jti=jti,
        created_at=now,
        last_activity_at=now,
        expires_at=expires_at,
        revoked=False,
    )
    db.add(session)
    db.flush()

    log_event(
        db,
        user_id=user.id,
        case_id=None,
        event_type="LOGIN_SUCCESS",
        details={"username": user.username, "session_id": str(session.id)},
        source_reference=source_reference,
    )
    db.commit()
    db.refresh(user)
    db.refresh(session)
    return user, token, session


def revoke_session(
    db: Session,
    *,
    user: User,
    session: UserSession,
    source_reference: str = "POST /api/auth/logout",
) -> None:
    """Immediately revoke a server-side session and record an audit event."""
    session.revoked = True
    log_event(
        db,
        user_id=user.id,
        case_id=None,
        event_type="LOGOUT",
        details={"username": user.username, "session_id": str(session.id)},
        source_reference=source_reference,
    )
    db.commit()
