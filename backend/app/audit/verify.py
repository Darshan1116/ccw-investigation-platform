"""Full audit hash-chain verification logic."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit.hash_chain import GENESIS_HASH, compute_event_hash
from app.audit.models import AuditEvent
from app.audit.schemas import AuditVerifyOut


def verify_audit_chain(db: Session) -> AuditVerifyOut:
    """Recompute every event's hash from genesis and detect any tampering."""
    events = (
        db.execute(select(AuditEvent).order_by(AuditEvent.occurred_at.asc()))
        .scalars()
        .all()
    )

    expected_previous_hash = GENESIS_HASH
    checked = 0

    for event in events:
        checked += 1
        if event.previous_hash != expected_previous_hash:
            return AuditVerifyOut(
                valid=False,
                checked_count=checked,
                first_broken_event_id=event.id,
                reason="previous_hash link mismatch",
            )

        recomputed_hash = compute_event_hash(
            previous_hash=event.previous_hash,
            event_id=event.id,
            user_id=event.user_id,
            case_id=event.case_id,
            event_type=event.event_type,
            source_reference=event.source_reference,
            machine_name=event.machine_name,
            details=event.details,
            occurred_at=event.occurred_at,
        )
        if event.event_hash != recomputed_hash:
            return AuditVerifyOut(
                valid=False,
                checked_count=checked,
                first_broken_event_id=event.id,
                reason="event_hash mismatch (row tampered)",
            )

        expected_previous_hash = event.event_hash

    return AuditVerifyOut(
        valid=True,
        checked_count=checked,
        first_broken_event_id=None,
        reason=None,
    )
