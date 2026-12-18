"""Authentication API routes."""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.auth.dependencies import get_current_session_and_user, get_current_user
from app.auth.models import UserSession
from app.auth.schemas import AuthUserOut, LoginOut, LoginRequest
from app.auth.service import authenticate_user, revoke_session
from app.core.db import get_db
from app.core.response import ok
from app.users.models import User

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/login")
def login(payload: LoginRequest, db: Session = Depends(get_db)) -> dict:
    """Authenticate credentials and return a short-lived JWT backed by a session row."""
    user, token, session = authenticate_user(
        db,
        username=payload.username.strip(),
        password=payload.password,
    )
    data = LoginOut(
        access_token=token,
        expires_at=session.expires_at,
        user=AuthUserOut.model_validate(user),
    )
    return ok(data.model_dump())


@router.post("/logout")
def logout(
    session_and_user: tuple[UserSession, User] = Depends(get_current_session_and_user),
    db: Session = Depends(get_db),
) -> dict:
    """Revoke the current server-side session immediately."""
    session, user = session_and_user
    revoke_session(db, user=user, session=session)
    return ok({"logged_out": True})


@router.get("/me")
def me(current_user: User = Depends(get_current_user)) -> dict:
    """Return the currently authenticated user profile."""
    return ok(AuthUserOut.model_validate(current_user).model_dump())
