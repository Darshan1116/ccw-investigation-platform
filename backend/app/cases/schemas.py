"""Pydantic schemas for cases, folder assignment, and access grants."""

from datetime import date, datetime, timezone
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _normalize_crime_date(value: datetime | date) -> datetime:
    """Normalize date or datetime inputs to timezone-aware UTC datetime."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)


class CaseCreateRequest(BaseModel):
    """Payload to register a new cybercrime investigation case."""

    crime_number: str = Field(min_length=1, max_length=120)
    crime_date: datetime | date
    police_station: str = Field(min_length=1, max_length=200)
    district: str = Field(min_length=1, max_length=150)
    description: str = Field(min_length=1)

    @field_validator("crime_date")
    @classmethod
    def coerce_crime_date(cls, value: datetime | date) -> datetime:
        return _normalize_crime_date(value)


class CaseUpdateRequest(BaseModel):
    """Payload to update case metadata or transition status."""

    crime_date: datetime | date | None = None
    police_station: str | None = Field(default=None, min_length=1, max_length=200)
    district: str | None = Field(default=None, min_length=1, max_length=150)
    description: str | None = Field(default=None, min_length=1)
    status: Literal["open", "under_review", "closed", "reopened"] | None = None
    reason: str | None = Field(default=None, min_length=3, max_length=500)

    @field_validator("crime_date")
    @classmethod
    def coerce_crime_date(cls, value: datetime | date | None) -> datetime | None:
        if value is None:
            return None
        return _normalize_crime_date(value)


class CaseReopenRequest(BaseModel):
    """Mandatory reason to reopen a closed case."""

    reason: str = Field(min_length=3, max_length=500)


class CaseAccessGrantRequest(BaseModel):
    """Admin request to grant or update user access to a case."""

    user_id: UUID
    permission: Literal["view", "edit"]


class CaseFolderAssignRequest(BaseModel):
    """Request to assign or (admin-only) reassign a case's evidence folder."""

    folder_path: str = Field(min_length=1)
    reason: str | None = Field(default=None, max_length=500)


class CaseFolderOut(BaseModel):
    """Assigned evidence folder representation."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    case_id: UUID
    folder_path: str
    assigned_by: UUID
    assigned_at: datetime


class CaseOut(BaseModel):
    """Case representation returned by API endpoints."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    crime_number: str
    crime_date: datetime
    police_station: str
    district: str
    description: str
    status: str
    created_by: UUID
    created_at: datetime
    updated_at: datetime
    folder: CaseFolderOut | None = None


class CaseAccessOut(BaseModel):
    """Case access grant representation."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    case_id: UUID
    user_id: UUID
    permission: str
    created_at: datetime
