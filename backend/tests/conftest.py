"""Pytest fixtures configuring a clean PostgreSQL database via Alembic and FastAPI TestClient."""

from collections.abc import Generator
import os
from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

# Set deterministic test env defaults BEFORE importing app modules.
# SAFETY GUARD: Refuse to run destructive migrations/TRUNCATE unless targeting ccw_test.
_DEFAULT_TEST_DB = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://ccw_user:ccw_dev_pass@127.0.0.1:5432/ccw_test",
)
if not _DEFAULT_TEST_DB.rstrip("/").endswith("/ccw_test"):
    raise RuntimeError(
        "Safety abort: TEST_DATABASE_URL must point exclusively to the 'ccw_test' database."
    )
os.environ["DATABASE_URL"] = _DEFAULT_TEST_DB
os.environ.setdefault("JWT_SECRET_KEY", "test-secret-key-at-least-32-bytes-long-12345")
os.environ.setdefault("APP_HOST", "127.0.0.1")

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.core.security import hash_password
from app.main import create_app
from app.users.models import User

_BACKEND_DIR = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session", autouse=True)
def apply_migrations() -> Generator[None, None, None]:
    """Run Alembic migrations cleanly on the test database."""
    alembic_cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", os.environ["DATABASE_URL"])

    command.downgrade(alembic_cfg, "base")
    command.upgrade(alembic_cfg, "head")
    yield
    command.downgrade(alembic_cfg, "base")


@pytest.fixture(autouse=True)
def clean_tables_and_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[Path, None, None]:
    """Truncate tables and isolate EVIDENCE_ROOTS to a temporary directory per test."""
    evidence_root = tmp_path / "evidence_root"
    evidence_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("EVIDENCE_ROOTS", str(evidence_root))
    monkeypatch.setenv("SESSION_INACTIVITY_MINUTES", "15")
    monkeypatch.setenv("MAX_FAILED_LOGIN_ATTEMPTS", "5")
    monkeypatch.setenv("ACCOUNT_LOCK_MINUTES", "15")
    get_settings.cache_clear()

    db = SessionLocal()
    try:
        db.execute(
            text(
                "TRUNCATE TABLE generated_documents, plan_changes, plan_steps, "
                "investigation_plans, chat_summaries, chat_messages, chat_sessions, "
                "model_sessions, evidence_rejected_rows, evidence_normalized_records, "
                "evidence_inventory_items, evidence_records, evidence_import_jobs, "
                "system_settings, audit_events, case_access, "
                "case_folders, cases, sessions, users CASCADE;"
            )
        )
        db.commit()
    finally:
        db.close()

    yield evidence_root
    get_settings.cache_clear()


@pytest.fixture
def evidence_root(clean_tables_and_env: Path) -> Path:
    """Return the per-test isolated EVIDENCE_ROOT directory."""
    return clean_tables_and_env


@pytest.fixture
def db() -> Generator[Session, None, None]:
    """Provide a SQLAlchemy session for direct DB assertions in tests."""
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def client() -> Generator[TestClient, None, None]:
    """Provide a FastAPI TestClient wired to the application."""
    app = create_app()
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def make_user(db: Session):
    """Factory fixture to insert a user directly into PostgreSQL."""

    def _create(username: str, password: str, role: str = "officer", is_active: bool = True) -> User:
        user = User(
            username=username,
            password_hash=hash_password(password),
            role=role,
            is_active=is_active,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return user

    return _create


@pytest.fixture
def login_headers(client: TestClient):
    """Helper fixture to log in via API and return Authorization headers."""

    def _login(username: str, password: str) -> dict[str, str]:
        resp = client.post(
            "/api/auth/login",
            json={"username": username, "password": password},
        )
        assert resp.status_code == 200, resp.text
        token = resp.json()["data"]["access_token"]
        return {"Authorization": f"Bearer {token}"}

    return _login
