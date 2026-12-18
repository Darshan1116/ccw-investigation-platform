"""Structured application error types and FastAPI exception handlers."""

from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.core.response import error_response


class AppError(Exception):
    """Base structured domain/API error."""

    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 400,
        details: Any = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details


class AuthError(AppError):
    """Authentication or session validation failure."""

    def __init__(
        self,
        code: str = "AUTH_INVALID",
        message: str = "Authentication failed.",
        status_code: int = 401,
    ) -> None:
        super().__init__(code=code, message=message, status_code=status_code)


class ForbiddenError(AppError):
    """Authorization failure."""

    def __init__(self, message: str = "Access denied.") -> None:
        super().__init__(code="FORBIDDEN", message=message, status_code=403)


class NotFoundError(AppError):
    """Resource not found."""

    def __init__(self, code: str = "NOT_FOUND", message: str = "Resource not found.") -> None:
        super().__init__(code=code, message=message, status_code=404)


class ConflictError(AppError):
    """Conflict with existing resource state."""

    def __init__(self, code: str = "CONFLICT", message: str = "Resource conflict.") -> None:
        super().__init__(code=code, message=message, status_code=409)


class PathNotAllowedError(AppError):
    """Evidence folder or file path violates allow-list or traversal rules."""

    def __init__(self, message: str = "Path is not allowed.") -> None:
        super().__init__(code="PATH_NOT_ALLOWED", message=message, status_code=400)


class ValidationDomainError(AppError):
    """Business rule or state transition validation failure."""

    def __init__(
        self,
        code: str = "VALIDATION_ERROR",
        message: str = "Validation failed.",
        details: Any = None,
    ) -> None:
        super().__init__(code=code, message=message, status_code=422, details=details)


def register_exception_handlers(app: FastAPI) -> None:
    """Register global exception handlers enforcing the standard response envelope."""

    @app.exception_handler(AppError)
    async def handle_app_error(_: Request, exc: AppError) -> JSONResponse:
        return error_response(
            code=exc.code,
            message=exc.message,
            status_code=exc.status_code,
            details=exc.details,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_request_validation(
        _: Request, exc: RequestValidationError
    ) -> JSONResponse:
        safe_errors = [
            {
                "loc": [str(part) for part in err.get("loc", [])],
                "msg": err.get("msg", "Invalid input"),
                "type": err.get("type", "value_error"),
            }
            for err in exc.errors()
        ]
        return error_response(
            code="VALIDATION_ERROR",
            message="Request validation failed.",
            status_code=422,
            details={"errors": safe_errors},
        )

    @app.exception_handler(HTTPException)
    async def handle_http_exception(_: Request, exc: HTTPException) -> JSONResponse:
        code = "HTTP_ERROR"
        if exc.status_code == 401:
            code = "AUTH_INVALID"
        elif exc.status_code == 403:
            code = "FORBIDDEN"
        elif exc.status_code == 404:
            code = "NOT_FOUND"
        message = exc.detail if isinstance(exc.detail, str) else "Request failed."
        return error_response(code=code, message=message, status_code=exc.status_code)

    @app.exception_handler(Exception)
    async def handle_unexpected_error(_: Request, __: Exception) -> JSONResponse:
        # Never leak stack traces or internal exception messages to clients.
        return error_response(
            code="INTERNAL_ERROR",
            message="An internal server error occurred.",
            status_code=500,
        )
