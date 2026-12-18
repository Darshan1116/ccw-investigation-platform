"""Safe evidence-root and case-folder path validation (traversal & symlink defense)."""

from pathlib import Path
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.cases.models import CaseFolder
from app.core.config import get_settings
from app.core.db import SessionLocal
from app.core.errors import NotFoundError, PathNotAllowedError


def _check_no_unsafe_components(raw_path: str) -> None:
    """Reject empty inputs, null bytes, and explicit '..' traversal segments."""
    if not raw_path or not raw_path.strip():
        raise PathNotAllowedError("Path cannot be empty.")
    if "\x00" in raw_path:
        raise PathNotAllowedError("Path contains null bytes.")
    parts = Path(raw_path).parts
    if ".." in parts:
        raise PathNotAllowedError("Path traversal ('..') is not permitted.")


def validate_folder_in_evidence_roots(folder_path: str | Path) -> Path:
    """Resolve realpath of a candidate evidence folder and verify it sits inside EVIDENCE_ROOTS.

    Blocks relative path traversal, non-existent targets, non-directory paths,
    and symlinks or junctions pointing outside configured EVIDENCE_ROOTS.
    """
    raw_str = str(folder_path)
    _check_no_unsafe_components(raw_str)

    candidate = Path(raw_str)
    if not candidate.is_absolute():
        raise PathNotAllowedError("Evidence folder path must be absolute.")

    try:
        resolved_target = candidate.resolve(strict=True)
    except OSError as exc:
        raise PathNotAllowedError(
            "Evidence folder does not exist or cannot be resolved."
        ) from exc

    if not resolved_target.is_dir():
        raise PathNotAllowedError("Evidence folder path must point to a directory.")

    roots = get_settings().evidence_root_paths
    if not roots:
        raise PathNotAllowedError("No EVIDENCE_ROOTS are configured.")

    for root in roots:
        try:
            resolved_root = root.resolve(strict=True)
        except OSError:
            continue
        if resolved_target.is_relative_to(resolved_root):
            return resolved_target

    raise PathNotAllowedError(
        "Evidence folder is outside the configured EVIDENCE_ROOTS allow-list."
    )


def validate_case_path(
    case_id: UUID,
    relative_path: str | Path,
    db: Session | None = None,
) -> Path:
    """Confirm that `relative_path` resolves strictly inside the case's assigned folder.

    Prevents path traversal, absolute path injection, and symlink escapes outside
    both the assigned case folder and configured EVIDENCE_ROOTS.
    """
    rel_str = str(relative_path)
    _check_no_unsafe_components(rel_str)

    rel = Path(rel_str)
    if rel.is_absolute() or rel.drive:
        raise PathNotAllowedError("Case relative_path must not be absolute.")

    own_session = db is None
    session = SessionLocal() if own_session else db
    try:
        folder = session.execute(
            select(CaseFolder).where(CaseFolder.case_id == case_id)
        ).scalar_one_or_none()
    finally:
        if own_session:
            session.close()

    if folder is None:
        raise NotFoundError(
            code="FOLDER_NOT_ASSIGNED",
            message="No evidence folder is assigned to this case.",
        )

    case_root = validate_folder_in_evidence_roots(folder.folder_path)
    joined = case_root / rel

    try:
        resolved_candidate = joined.resolve(strict=False)
    except OSError as exc:
        raise PathNotAllowedError("Candidate path could not be resolved.") from exc

    if not resolved_candidate.is_relative_to(case_root):
        raise PathNotAllowedError(
            "Resolved path escapes the assigned case evidence folder."
        )

    # Also ensure resolved path still stays inside an allowed EVIDENCE_ROOT.
    roots = get_settings().evidence_root_paths
    in_root = False
    for root in roots:
        try:
            resolved_root = root.resolve(strict=True)
        except OSError:
            continue
        if resolved_candidate.is_relative_to(resolved_root):
            in_root = True
            break

    if not in_root:
        raise PathNotAllowedError(
            "Resolved path escapes configured EVIDENCE_ROOTS."
        )

    return resolved_candidate
