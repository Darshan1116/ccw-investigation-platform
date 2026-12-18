"""Pydantic schemas for admin user management."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class UserCreateRequest(BaseModel):
    """Create user payload."""

    username: str = Field(min_length=3, max_length=150, pattern=r"^[A-Za-z0-9_.-]+$")
    password: str = Field(min_length=8, max_length=256)
    role: Literal["admin", "officer"] = "officer"
    is_active: bool = True


class UserUpdateRequest(BaseModel):
    """Update user role or activation status."""

    role: Literal["admin", "officer"] | None = None
    is_active: bool | None = None


class UserOut(BaseModel):
    """Public user representation (never includes password_hash)."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    username: str
    role: str
    is_active: bool
    failed_attempts: int
    locked_until: datetime | None
    created_at: datetime
