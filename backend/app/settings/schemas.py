"""Pydantic schemas for admin-only versioned system settings."""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class SettingPutRequest(BaseModel):
    """Payload to create or update a JSONB system setting."""

    value: dict[str, Any]


class SettingOut(BaseModel):
    """Versioned system setting representation."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    key: str
    value: dict[str, Any]
    version: int
    updated_by: UUID
    updated_at: datetime
