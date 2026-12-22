"""Application configuration loaded from environment variables."""

from functools import lru_cache
import ipaddress
from pathlib import Path
import socket
from typing import List
from urllib.parse import urlparse

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Resolve repository root so .env is found whether launched from root or backend/
_REPO_ROOT = Path(__file__).resolve().parents[3]
_DEFAULT_ENV_FILE = _REPO_ROOT / ".env"


def validate_local_ollama_url(value: str) -> str:
    """Ensure the Ollama base URL targets only a local loopback host."""
    cleaned = value.strip().rstrip("/")
    if not cleaned:
        raise ValueError("OLLAMA_BASE_URL must not be empty.")

    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("OLLAMA_BASE_URL must use http or https on localhost.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("OLLAMA_BASE_URL must not contain embedded credentials.")

    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("OLLAMA_BASE_URL must specify a local hostname.")

    if host != "localhost":
        try:
            addr = ipaddress.ip_address(host)
        except ValueError as exc:
            raise ValueError(
                "OLLAMA_BASE_URL must target localhost or a loopback IP address."
            ) from exc
        if not addr.is_loopback:
            raise ValueError(
                "OLLAMA_BASE_URL must target localhost or a loopback IP address."
            )

    return cleaned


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

    # Local AI runtime configuration (offline-first, local Ollama only)
    ai_provider: str = Field(default="ollama")
    ollama_base_url: str = Field(default="http://127.0.0.1:11434")
    ollama_model: str = Field(default="llama3.1:8b")
    ollama_timeout_seconds: float = Field(default=30.0, gt=0, le=600)
    ai_documents_dir: str = Field(default=str(Path(__file__).resolve().parents[2] / "storage" / "ai_documents"))

    @field_validator("app_host")
    @classmethod
    def enforce_localhost_binding(cls, value: str) -> str:
        """Restrict backend binding strictly to 127.0.0.1 (offline-first policy)."""
        if value.strip() != "127.0.0.1":
            raise ValueError("APP_HOST must be 127.0.0.1 for local-only deployment.")
        return "127.0.0.1"

    @field_validator("ai_provider")
    @classmethod
    def normalize_ai_provider(cls, value: str) -> str:
        """Normalize configured AI provider identifier."""
        cleaned = value.strip().lower()
        if not cleaned:
            raise ValueError("AI_PROVIDER must not be empty.")
        return cleaned

    @field_validator("ollama_base_url")
    @classmethod
    def enforce_local_ollama_url(cls, value: str) -> str:
        """Reject remote or non-loopback Ollama URLs."""
        return validate_local_ollama_url(value)

    @field_validator("ollama_model")
    @classmethod
    def normalize_ollama_model(cls, value: str) -> str:
        """Ensure a non-empty local model name is configured."""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("OLLAMA_MODEL must not be empty.")
        return cleaned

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
