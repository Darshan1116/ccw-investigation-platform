"""FastAPI application entrypoint for the Cyber Crime Wing foundation layer."""

from fastapi import Depends, FastAPI
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.ai.router import router as ai_router
from app.audit.router import router as audit_router
from app.auth.router import router as auth_router
from app.cases.router import router as cases_router
from app.evidence.router import router as evidence_router
from app.core.config import get_settings
from app.core.db import get_db
from app.core.errors import AppError, register_exception_handlers
from app.core.response import ok
from app.settings.router import router as settings_router
from app.users.router import router as users_router


def create_app() -> FastAPI:
    """Construct and configure the FastAPI application instance."""
    app = FastAPI(
        title="Cyber Crime Wing Investigation Platform - Foundation",
        version="0.1.0",
        docs_url="/docs",
        redoc_url="/redoc",
    )

    register_exception_handlers(app)

    app.include_router(auth_router)
    app.include_router(users_router)
    app.include_router(cases_router)
    app.include_router(evidence_router)
    app.include_router(audit_router)
    app.include_router(settings_router)
    app.include_router(ai_router)

    @app.get("/api/health", tags=["health"])
    def health_check(db: Session = Depends(get_db)) -> dict:
        """Verify service liveness and local PostgreSQL connectivity."""
        try:
            db.execute(text("SELECT 1"))
        except Exception as exc:
            raise AppError(
                code="DB_UNAVAILABLE",
                message="Database connectivity check failed.",
                status_code=503,
            ) from exc
        return ok({"status": "healthy", "database": "connected"})

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    settings = get_settings()
    uvicorn.run(
        "app.main:app",
        host=settings.app_host,
        port=settings.app_port,
        reload=False,
    )
