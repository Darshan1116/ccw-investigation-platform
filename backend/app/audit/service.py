"""Audit event persistence service with advisory-locked hash chaining."""

from datetime import datetime, timedelta, timezone
from typing import Any
import uuid
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.audit.hash_chain import (
    AUDIT_CHAIN_LOCK_ID,
    GENESIS_HASH,
    compute_event_hash,
    normalize_details,
)
from app.audit.models import AuditEvent
from app.core.config import get_settings
from app.core.security import utc_now


def log_event(
    db: Session,
    user_id: UUID | None,
    case_id: UUID | None,
    event_type: str,
    details: dict[str, Any] | None = None,
    source_reference: str | None = None,
    *,
    commit: bool = False,
) -> AuditEvent:
    """Append a hash-chained audit event inside the current transaction.

    Uses a PostgreSQL transaction-scoped advisory lock so concurrent writers
    never fork the hash chain. Callers should commit the session unless
    `commit=True` is explicitly passed.
    """
    db.execute(
        text("SELECT pg_advisory_xact_lock(:lock_id)"),
        {"lock_id": AUDIT_CHAIN_LOCK_ID},
    )

    last_event = db.execute(
        select(AuditEvent).order_by(AuditEvent.occurred_at.desc()).limit(1)
    ).scalar_one_or_none()

    previous_hash = last_event.event_hash if last_event is not None else GENESIS_HASH

    occurred_at = utc_now()
    if last_event is not None:
        last_ts = last_event.occurred_at.astimezone(timezone.utc)
        if occurred_at <= last_ts:
            # Guarantee strictly monotonic UTC timestamps inside the locked chain.
            occurred_at = last_ts + timedelta(microseconds=1)

    event_id = uuid.uuid4()
    machine_name = get_settings().machine_name
    clean_details = normalize_details(details)

    event_hash = compute_event_hash(
        previous_hash=previous_hash,
        event_id=event_id,
        user_id=user_id,
        case_id=case_id,
        event_type=event_type,
        source_reference=source_reference,
        machine_name=machine_name,
        details=clean_details,
        occurred_at=occurred_at,
    )

    event = AuditEvent(
        id=event_id,
        user_id=user_id,
        case_id=case_id,
        event_type=event_type,
        source_reference=source_reference,
        machine_name=machine_name,
        details=clean_details,
        occurred_at=occurred_at,
        previous_hash=previous_hash,
        event_hash=event_hash,
    )
    db.add(event)
    db.flush()

    if commit:
        db.commit()
        db.refresh(event)

    return event


def list_audit_events(
    db: Session,
    *,
    case_id: UUID | None = None,
    user_id: UUID | None = None,
    event_type: str | None = None,
    from_date: datetime | None = None,
    to_date: datetime | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[AuditEvent], int]:
    """Query audit events with optional filters and pagination."""
    stmt = select(AuditEvent)
    count_stmt = select(func.count(AuditEvent.id))

    filters = []
    if case_id is not None:
        filters.append(AuditEvent.case_id == case_id)
    if user_id is not None:
        filters.append(AuditEvent.user_id == user_id)
    if event_type is not None:
        filters.append(AuditEvent.event_type == event_type)
    if from_date is not None:
        filters.append(AuditEvent.occurred_at >= from_date)
    if to_date is not None:
        filters.append(AuditEvent.occurred_at <= to_date)

    if filters:
        stmt = stmt.where(*filters)
        count_stmt = count_stmt.where(*filters)

    total = db.execute(count_stmt).scalar_one()
    items = (
        db.execute(
            stmt.order_by(AuditEvent.occurred_at.desc()).limit(limit).offset(offset)
        )
        .scalars()
        .all()
    )
    return list(items), int(total)


def list_case_history(db: Session, case_id: UUID) -> list[AuditEvent]:
    """Return chronological audit history for a specific case."""
    return list(
        db.execute(
            select(AuditEvent)
            .where(AuditEvent.case_id == case_id)
            .order_by(AuditEvent.occurred_at.asc())
        )
        .scalars()
        .all()
    )
