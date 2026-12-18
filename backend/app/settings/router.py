"""Admin-only versioned system settings routes."""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.auth.dependencies import require_role
from app.core.db import get_db
from app.core.response import ok
from app.settings.schemas import SettingOut, SettingPutRequest
from app.settings.service import get_setting, upsert_setting
from app.users.models import User

router = APIRouter(prefix="/api/settings", tags=["settings"])


@router.get("/{key}")
def get_setting_endpoint(
    key: str,
    _: User = Depends(require_role("admin")),
    db: Session = Depends(get_db),
) -> dict:
    """Retrieve a versioned system setting by key (admin only)."""
    setting = get_setting(db, key)
    return ok(SettingOut.model_validate(setting).model_dump())


@router.put("/{key}")
def put_setting_endpoint(
    key: str,
    payload: SettingPutRequest,
    actor: User = Depends(require_role("admin")),
    db: Session = Depends(get_db),
) -> dict:
    """Create or update a system setting with automatic versioning and audit (admin only)."""
    setting = upsert_setting(
        db,
        key=key,
        value=payload.value,
        actor=actor,
        source_reference=f"PUT /api/settings/{key}",
    )
    return ok(SettingOut.model_validate(setting).model_dump())
