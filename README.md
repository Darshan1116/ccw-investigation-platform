# Cyber Crime Wing Investigation Platform — Foundation Layer

Offline-first, localhost-only (`127.0.0.1`) backend foundation providing Argon2id authentication, server-side session revocation and inactivity expiry, RBAC & case-level access control, safe read-only evidence-folder containment, streaming SHA-256 file hashing, versioned system settings, and an immutable hash-chained PostgreSQL audit trail.

## Prerequisites
- Python 3.11+
- Local PostgreSQL 15+ running on `127.0.0.1:5432` with a database and user matching `.env`.

## Quick Setup (6 Commands)

Run from the repository root (`c:\TN police Hacathon` or project root):

```powershell
# 1. Create virtual environment
python -m venv backend\.venv

# 2. Install dependencies
backend\.venv\Scripts\pip.exe install -r backend\requirements.txt

# 3. Create .env from template (then edit DATABASE_URL, JWT_SECRET_KEY, EVIDENCE_ROOTS)
Copy-Item .env.example .env

# 4. Run database migrations (from backend/)
Push-Location backend; .\.venv\Scripts\alembic.exe upgrade head

# 5. Seed local demo data (prints generated credentials once)
.\.venv\Scripts\python.exe scripts\seed.py

# 6. Start the backend server (127.0.0.1 only)
.\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8000
```

> On Linux/macOS, replace `backend\.venv\Scripts\...` with `backend/.venv/bin/...` and `cp .env.example .env`.

## Running Tests

Set `TEST_DATABASE_URL` (or `DATABASE_URL`) to a dedicated local PostgreSQL test database, then run:

```powershell
cd backend
.\.venv\Scripts\pytest.exe
```

## Reusable Teammate Interfaces (`app.shared`)

Downstream modules (parsing, analytics, AI, scoring) can import directly from `app.shared`:
- `get_db`: SQLAlchemy session dependency
- `get_current_user`, `require_role("admin")`, `require_case_access("view" | "edit")`: FastAPI auth/RBAC dependencies
- `log_event(db, user_id, case_id, event_type, details, source_reference)`: advisory-locked hash-chained audit writer
- `sha256_file(path)`, `sha256_bytes(data)`: read-only streaming SHA-256 helpers
- `validate_case_path(case_id, relative_path)`: containment verifier inside the case folder & `EVIDENCE_ROOTS`
- `ok`, `success_response`, `error_response`, `Envelope`, `AppError` subclasses

## Documentation
- [API Contracts](docs/api-contracts.md)
- [Database Schema](docs/database-schema.md)
