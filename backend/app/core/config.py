"""Application configuration loaded from environment variables."""

from functools import lru_cache
from pathlib import Path
import socket
from typing import List

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Resolve repository root so .env is found whether launched from root or backend/
_REPO_ROOT = Path(__file__).resolve().parents[3]
_DEFAULT_ENV_FILE = _REPO_ROOT / ".env"


class Settings(BaseSettings):
    """Strongly-typed application settings loaded from .env and environment."""

    model_config = SettingsConfigDict(
        env_file=str(_DEFAULT_ENV_FILE) if _DEFAULT_ENV_FILE.exists() else ".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_host: str = Field(default="127.0.0.1")
    app_port: int = Field(default=8000, ge=1, le=65535)
    app_env: str = Field(default="development")

    database_url: str = Field(
        default="postgresql+psycopg://ccw_user:change_me_strong_password@127.0.0.1:5432/ccw_investigation"
    )

    jwt_secret_key: str = Field(default="dev-only-change-in-env-before-deployment-32bytes")
    jwt_algorithm: str = Field(default="HS256")
    jwt_expiry_minutes: int = Field(default=60, ge=1)
    session_inactivity_minutes: int = Field(default=15, ge=1)

    max_failed_login_attempts: int = Field(default=5, ge=1)
    account_lock_minutes: int = Field(default=15, ge=1)

    evidence_roots: str = Field(default="C:\\ccw_evidence_root")
    machine_name: str = Field(default_factory=socket.gethostname)

    @field_validator("app_host")
    @classmethod
    def enforce_localhost_binding(cls, value: str) -> str:
        """Restrict backend binding strictly to 127.0.0.1 (offline-first policy)."""
        if value.strip() != "127.0.0.1":
            raise ValueError("APP_HOST must be 127.0.0.1 for local-only deployment.")
        return "127.0.0.1"

    @property
    def evidence_root_paths(self) -> List[Path]:
        """Return resolved realpaths for all configured EVIDENCE_ROOTS."""
        roots: List[Path] = []
        for raw in self.evidence_roots.split(","):
            cleaned = raw.strip()
            if cleaned:
                roots.append(Path(cleaned).resolve(strict=False))
        return roots


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached Settings instance."""
    return Settings()
