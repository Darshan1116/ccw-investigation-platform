"""Helper bridging folder path containment for standalone JSON and Member 1 `validate_case_path`."""

from pathlib import Path
from typing import Type

from app.evidence.repository import EvidenceWorkflowRepository


def resolve_case_target_folder(
    case_id: str,
    requested_folder: str,
    repo: EvidenceWorkflowRepository,
    error_cls: Type[Exception],
) -> tuple[Path, Path]:
    """Validate `requested_folder` strictly inside the case's assigned directory.

    When running against `PostgresEvidenceRepository`, reuses Member 1's
    `validate_case_path` and raises `PathNotAllowedError` / `NotFoundError` directly.
    When running in standalone JSON mode, raises `error_cls` (`FolderAccessError`).
    """
    from app.evidence.repository import PostgresEvidenceRepository

    if isinstance(repo, PostgresEvidenceRepository):
        from uuid import UUID

        from app.core.errors import PathNotAllowedError
        from app.integrity.paths import validate_case_path

        cid = UUID(str(case_id))
        assigned_root = repo.get_case_assigned_root(case_id)
        if assigned_root is None:
            from app.core.errors import NotFoundError

            raise NotFoundError(
                code="FOLDER_NOT_ASSIGNED",
                message="No evidence folder is assigned to this case.",
            )

        cleaned = requested_folder.strip() if requested_folder else "."
        if cleaned in ("", "."):
            candidate = assigned_root
        else:
            req = Path(cleaned)
            if req.is_absolute() or req.drive:
                # Permit absolute paths only if they sit inside assigned_root
                try:
                    resolved_abs = req.resolve(strict=True)
                except OSError as exc:
                    raise PathNotAllowedError(
                        "Target folder does not exist or cannot be resolved."
                    ) from exc
                if not resolved_abs.is_relative_to(assigned_root):
                    raise PathNotAllowedError(
                        "Requested folder path is outside the assigned case evidence folder."
                    )
                rel = resolved_abs.relative_to(assigned_root)
                candidate = assigned_root if str(rel) == "." else validate_case_path(cid, rel, db=repo.db)
            else:
                candidate = validate_case_path(cid, cleaned, db=repo.db)

        if not candidate.exists() or not candidate.is_dir():
            raise PathNotAllowedError(
                f"Target folder does not exist or is not a directory: '{requested_folder}'."
            )
        return assigned_root, candidate

    # Standalone JSON repository fallback
    if "\x00" in requested_folder:
        raise error_cls(400, "INVALID_FOLDER_PATH", "Folder path contains invalid null bytes.")

    raw_parts = Path(requested_folder).parts
    if ".." in raw_parts:
        raise error_cls(
            403,
            "PATH_ACCESS_DENIED",
            "Path traversal ('..') is not permitted outside the officer-assigned case folder.",
        )

    assigned_root = repo.get_case_assigned_root(case_id)
    if assigned_root is None:
        raise error_cls(
            403,
            "CASE_FOLDER_NOT_ASSIGNED",
            f"No officer-assigned evidence folder is registered for case '{case_id}'.",
        )

    assigned_root_resolved = assigned_root.resolve()
    req_path = Path(requested_folder)
    candidate = (req_path if req_path.is_absolute() else (assigned_root_resolved / req_path)).resolve()

    if not candidate.is_relative_to(assigned_root_resolved):
        raise error_cls(
            403,
            "PATH_ACCESS_DENIED",
            "Requested folder path is outside the officer-assigned directory for this case.",
        )

    if not candidate.exists() or not candidate.is_dir():
        raise error_cls(
            400,
            "INVALID_FOLDER_PATH",
            f"Target folder does not exist or is not a directory: '{requested_folder}'.",
        )

    return assigned_root_resolved, candidate
