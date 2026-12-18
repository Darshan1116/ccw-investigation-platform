"""Pydantic schemas for audit trail responses."""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class AuditEventOut(BaseModel):
    """Serialized audit event record."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID | None
    case_id: UUID | None
    event_type: str
    source_reference: str | None
    machine_name: str
    details: dict[str, Any]
    occurred_at: datetime
    previous_hash: str
    event_hash: str


class AuditListOut(BaseModel):
    """Paginated audit log response."""

    items: list[AuditEventOut]
    total: int
    limit: int
    offset: int


class AuditVerifyOut(BaseModel):
    """Result of recomputing and verifying the full audit hash chain."""

    valid: bool
    checked_count: int
    first_broken_event_id: UUID | None = None
    reason: str | None = None
