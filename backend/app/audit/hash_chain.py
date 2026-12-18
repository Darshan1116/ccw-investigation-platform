"""Canonical JSON serialization and SHA-256 hash chaining for audit events."""

from datetime import datetime, timezone
import hashlib
import json
from typing import Any
from uuid import UUID

from fastapi.encoders import jsonable_encoder

GENESIS_HASH = "0" * 64
AUDIT_CHAIN_LOCK_ID = 904211337


def normalize_details(details: dict[str, Any] | None) -> dict[str, Any]:
    """Normalize event details into pure JSON-compatible primitives."""
    if not details:
        return {}
    encoded = jsonable_encoder(details)
    if not isinstance(encoded, dict):
        return {"value": encoded}
    return encoded


def format_utc_timestamp(ts: datetime) -> str:
    """Format a timezone-aware UTC timestamp with fixed 6-digit microseconds."""
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    else:
        ts = ts.astimezone(timezone.utc)
    return ts.strftime("%Y-%m-%dT%H:%M:%S.%f+00:00")


def canonical_event_json(
    *,
    event_id: UUID,
    user_id: UUID | None,
    case_id: UUID | None,
    event_type: str,
    source_reference: str | None,
    machine_name: str,
    details: dict[str, Any] | None,
    occurred_at: datetime,
) -> str:
    """Build deterministic canonical JSON for an audit event's immutable fields."""
    payload = {
        "case_id": str(case_id) if case_id is not None else None,
        "details": normalize_details(details),
        "event_type": event_type,
        "id": str(event_id),
        "machine_name": machine_name,
        "occurred_at": format_utc_timestamp(occurred_at),
        "source_reference": source_reference,
        "user_id": str(user_id) if user_id is not None else None,
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def compute_event_hash(
    *,
    previous_hash: str,
    event_id: UUID,
    user_id: UUID | None,
    case_id: UUID | None,
    event_type: str,
    source_reference: str | None,
    machine_name: str,
    details: dict[str, Any] | None,
    occurred_at: datetime,
) -> str:
    """Compute SHA-256(previous_hash + canonical_event_json)."""
    canonical = canonical_event_json(
        event_id=event_id,
        user_id=user_id,
        case_id=case_id,
        event_type=event_type,
        source_reference=source_reference,
        machine_name=machine_name,
        details=details,
        occurred_at=occurred_at,
    )
    digest_input = (previous_hash + canonical).encode("utf-8")
    return hashlib.sha256(digest_input).hexdigest()
