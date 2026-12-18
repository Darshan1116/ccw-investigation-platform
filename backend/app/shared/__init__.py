"""Reusable foundation interfaces exported for downstream investigation modules.

Teammate modules (parsing, analytics, AI, scoring) should import from `app.shared`
rather than reaching into internal implementation files.
"""

from app.audit.service import log_event
from app.auth.dependencies import (
    get_current_user,
    require_case_access,
    require_role,
)
from app.core.db import get_db
from app.core.errors import (
    AppError,
    AuthError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    PathNotAllowedError,
    ValidationDomainError,
)
from app.core.response import (
    Envelope,
    ErrorDetail,
    error_response,
    ok,
    success_response,
)
from app.integrity.hashing import sha256_bytes, sha256_file
from app.integrity.paths import validate_case_path

__all__ = [
    # Database session dependency
    "get_db",
    # Auth & authorization FastAPI dependencies
    "get_current_user",
    "require_role",
    "require_case_access",
    # Tamper-evident audit logging
    "log_event",
    # Read-only evidence integrity & path containment
    "sha256_file",
    "sha256_bytes",
    "validate_case_path",
    # Standard response envelope helpers & domain errors
    "Envelope",
    "ErrorDetail",
    "ok",
    "success_response",
    "error_response",
    "AppError",
    "AuthError",
    "ForbiddenError",
    "NotFoundError",
    "ConflictError",
    "PathNotAllowedError",
    "ValidationDomainError",
]
