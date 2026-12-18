"""Local demo seed script for the Cyber Crime Wing foundation layer.

Creates 1 admin, 2 officers, 3 synthetic cases, and 1 assigned test folder inside
EVIDENCE_ROOTS. Generates random local demo passwords and prints them once.
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import secrets
import sys

# Ensure `app` is importable when invoked as `python scripts/seed.py` from backend/
_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from sqlalchemy import select

from app.audit.service import log_event
from app.cases.models import Case, CaseFolder
from app.core.config import get_settings
from app.core.db import SessionLocal
from app.core.security import hash_password, utc_now
from app.users.models import User


def seed() -> None:
    """Populate initial local demo data if not already present."""
    settings = get_settings()
    roots = settings.evidence_root_paths
    if not roots:
        raise RuntimeError("EVIDENCE_ROOTS must configure at least one directory.")

    evidence_root = roots[0]
    test_case_folder = evidence_root / "case_2026_001"
    test_case_folder.mkdir(parents=True, exist_ok=True)
    sample_file = test_case_folder / "complaint_summary.txt"
    if not sample_file.exists():
        sample_file.write_text(
            "Synthetic test evidence artifact for local CCW foundation verification.\n",
            encoding="utf-8",
        )

    db = SessionLocal()
    try:
        existing_admin = db.execute(
            select(User).where(User.username == "ccw_admin")
        ).scalar_one_or_none()
        if existing_admin is not None:
            print("Seed data already present (ccw_admin exists). Skipping.")
            return

        credentials: list[tuple[str, str, str]] = []

        def _make_user(username: str, role: str) -> User:
            password = secrets.token_urlsafe(12)
            user = User(
                username=username,
                password_hash=hash_password(password),
                role=role,
                is_active=True,
            )
            db.add(user)
            db.flush()
            credentials.append((username, role, password))
            return user

        admin = _make_user("ccw_admin", "admin")
        officer1 = _make_user("officer_arun", "officer")
        officer2 = _make_user("officer_priya", "officer")

        for u in (admin, officer1, officer2):
            log_event(
                db,
                user_id=admin.id,
                case_id=None,
                event_type="USER_CREATED",
                details={"target_user_id": str(u.id), "target_username": u.username, "role": u.role},
                source_reference="scripts/seed.py",
            )

        now = utc_now()
        cases_spec = [
            (
                "CCW-2026-0001",
                now - timedelta(days=5),
                "Cyber Crime PS - Chennai Central",
                "Chennai",
                "Synthetic UPI phishing and unauthorized bank debit complaint.",
                officer1,
            ),
            (
                "CCW-2026-0002",
                now - timedelta(days=3),
                "Cyber Crime PS - Coimbatore",
                "Coimbatore",
                "Synthetic business email compromise (BEC) wire fraud complaint.",
                officer1,
            ),
            (
                "CCW-2026-0003",
                now - timedelta(days=1),
                "Cyber Crime PS - Madurai",
                "Madurai",
                "Synthetic social media impersonation and extortion complaint.",
                officer2,
            ),
        ]

        created_cases: list[Case] = []
        for crime_no, cdate, station, district, desc, owner in cases_spec:
            c = Case(
                crime_number=crime_no,
                crime_date=cdate.astimezone(timezone.utc),
                police_station=station,
                district=district,
                description=desc,
                status="open",
                created_by=owner.id,
                created_at=now,
                updated_at=now,
            )
            db.add(c)
            db.flush()
            log_event(
                db,
                user_id=owner.id,
                case_id=c.id,
                event_type="CASE_CREATED",
                details={"crime_number": c.crime_number, "status": c.status},
                source_reference="scripts/seed.py",
            )
            created_cases.append(c)

        resolved_folder = test_case_folder.resolve(strict=True)
        folder = CaseFolder(
            case_id=created_cases[0].id,
            folder_path=str(resolved_folder),
            assigned_by=admin.id,
            assigned_at=now,
        )
        db.add(folder)
        db.flush()
        log_event(
            db,
            user_id=admin.id,
            case_id=created_cases[0].id,
            event_type="FOLDER_ASSIGNED",
            details={"folder_path": folder.folder_path},
            source_reference="scripts/seed.py",
        )

        db.commit()

        print("=== Local Demo Seed Complete (save these credentials; printed once) ===")
        for uname, urole, upass in credentials:
            print(f"  {urole:8s} | username={uname} | password={upass}")
        print(f"Seeded 3 cases; assigned folder '{resolved_folder}' to {created_cases[0].crime_number}.")
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    seed()
