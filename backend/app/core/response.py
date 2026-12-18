"""Standard API response envelope helpers."""

from typing import Any, Generic, Literal, TypeVar

from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

T = TypeVar("T")


class ErrorDetail(BaseModel):
    """Structured error object returned inside the response envelope."""

    code: str
    message: str
    details: Any | None = None


class Envelope(BaseModel, Generic[T]):
    """Standard response envelope used by every endpoint."""

    status: Literal["success", "error"]
    data: T | dict[str, Any] = Field(default_factory=dict)
    error: ErrorDetail | None = None


def ok(data: Any = None) -> dict[str, Any]:
    """Build a success envelope dict suitable for FastAPI JSON serialization."""
    return {
        "status": "success",
        "data": data if data is not None else {},
        "error": None,
    }


def success_response(data: Any = None, status_code: int = 200) -> JSONResponse:
    """Build a JSONResponse containing a standard success envelope."""
    return JSONResponse(
        status_code=status_code,
        content=jsonable_encoder(ok(data)),
    )


def error_response(
    code: str,
    message: str,
    status_code: int = 400,
    details: Any = None,
) -> JSONResponse:
    """Build a JSONResponse containing a standard error envelope."""
    payload = {
        "status": "error",
        "data": {},
        "error": {
            "code": code,
            "message": message,
            "details": details,
        },
    }
    return JSONResponse(status_code=status_code, content=jsonable_encoder(payload))
