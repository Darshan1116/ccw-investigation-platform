"""Admin-only versioned system settings service."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit.service import log_event
from app.core.errors import NotFoundError
from app.core.security import utc_now
from app.settings.models import SystemSetting
from app.users.models import User


def get_setting(db: Session, key: str) -> SystemSetting:
    """Retrieve a system setting by key or raise NotFoundError."""
    setting = db.execute(
        select(SystemSetting).where(SystemSetting.key == key)
    ).scalar_one_or_none()
    if setting is None:
        raise NotFoundError(
            code="SETTING_NOT_FOUND",
            message=f"System setting '{key}' not found.",
        )
    return setting


def upsert_setting(
    db: Session,
    *,
    key: str,
    value: dict,
    actor: User,
    source_reference: str,
) -> SystemSetting:
    """Create or update a system setting, incrementing version and auditing change."""
    existing = db.execute(
        select(SystemSetting).where(SystemSetting.key == key)
    ).scalar_one_or_none()
    now = utc_now()

    if existing is None:
        setting = SystemSetting(
            key=key,
            value=value,
            version=1,
            updated_by=actor.id,
            updated_at=now,
        )
        db.add(setting)
        db.flush()
        log_event(
            db,
            user_id=actor.id,
            case_id=None,
            event_type="SETTING_CREATED",
            details={"key": key, "version": 1, "value": value},
            source_reference=source_reference,
        )
    else:
        prev_version = existing.version
        prev_value = existing.value
        existing.value = value
        existing.version = prev_version + 1
        existing.updated_by = actor.id
        existing.updated_at = now
        setting = existing
        db.flush()
        log_event(
            db,
            user_id=actor.id,
            case_id=None,
            event_type="SETTING_UPDATED",
            details={
                "key": key,
                "previous_version": prev_version,
                "new_version": setting.version,
                "previous_value": prev_value,
                "new_value": value,
            },
            source_reference=source_reference,
        )

    db.commit()
    db.refresh(setting)
    return setting
