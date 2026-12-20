"""Evidence persistence repositories: standalone JSON (preserved) and integrated PostgreSQL.

- `JsonFileWorkflowRepository` is preserved intact for standalone/offline JSON mode.
- `PostgresEvidenceRepository` uses Member 1's existing `SessionLocal`, `CaseFolder`,
  `Case`, `CaseAccess`, and `validate_folder_in_evidence_roots` / `validate_case_path`.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple
from uuid import UUID
import uuid

from app.evidence import config as ev_config
from app.evidence.persistence_adapter import AdaptedPersistencePayload

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


class EvidenceWorkflowRepository(ABC):
    """Persistence contract for case inventory items and import jobs."""

    @abstractmethod
    def get_case_assigned_root(self, case_id: str) -> Optional[Path]:
        """Return the officer-assigned root directory for a case, if registered."""

    @abstractmethod
    def save_inventory_items(self, case_id: str, items: List[Dict[str, Any]]) -> None:
        """Persist scanned inventory items for a case."""

    @abstractmethod
    def list_inventory_items(
        self,
        case_id: str,
        evidence_category: Optional[str] = None,
        scan_status: Optional[str] = None,
        duplicate_status: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """List inventory items for a case with optional filters."""

    @abstractmethod
    def get_inventory_item(self, file_id: str) -> Optional[Dict[str, Any]]:
        """Fetch a single inventory item by id or external_ref."""

    @abstractmethod
    def update_inventory_item(self, file_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Update fields of an existing inventory item."""

    @abstractmethod
    def create_import_job(self, job: Dict[str, Any]) -> None:
        """Persist a newly created import job."""

    @abstractmethod
    def update_import_job(self, job_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Update status/counters/results on an existing import job."""

    @abstractmethod
    def get_import_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        """Fetch an import job by id or external_ref."""


# ==============================================================================
# Preserved Standalone JSON Persistence
# ==============================================================================


class JsonFileWorkflowRepository(EvidenceWorkflowRepository):
    """File-backed isolated repository stored under backend/storage/workflow/."""

    def __init__(self, workflow_dir: Optional[Path] = None) -> None:
        self._workflow_dir = workflow_dir

    @property
    def workflow_dir(self) -> Path:
        base = self._workflow_dir if self._workflow_dir is not None else ev_config.WORKFLOW_DIR
        base.mkdir(parents=True, exist_ok=True)
        (base / "inventory").mkdir(parents=True, exist_ok=True)
        (base / "jobs").mkdir(parents=True, exist_ok=True)
        return base

    def _inv_path(self, case_id: str) -> Path:
        safe = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in case_id)
        return self.workflow_dir / "inventory" / f"{safe}.json"

    def _job_path(self, job_id: str) -> Path:
        safe = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in job_id)
        return self.workflow_dir / "jobs" / f"{safe}.json"

    def _load_case_inv(self, case_id: str) -> List[Dict[str, Any]]:
        p = self._inv_path(case_id)
        if not p.exists():
            return []
        with open(p, "r", encoding="utf-8") as handle:
            return json.load(handle)

    def _write_case_inv(self, case_id: str, items: List[Dict[str, Any]]) -> None:
        p = self._inv_path(case_id)
        with open(p, "w", encoding="utf-8") as handle:
            json.dump(items, handle, indent=2, ensure_ascii=False)

    def get_case_assigned_root(self, case_id: str) -> Optional[Path]:
        if case_id in ev_config.CASE_ASSIGNED_FOLDERS:
            return Path(ev_config.CASE_ASSIGNED_FOLDERS[case_id]).resolve()

        roots_file = self.workflow_dir / "case_roots.json"
        if roots_file.exists():
            try:
                with open(roots_file, "r", encoding="utf-8") as handle:
                    mapping = json.load(handle)
                if case_id in mapping:
                    return Path(mapping[case_id]).resolve()
            except Exception:
                pass

        if all(c.isalnum() or c in ("-", "_") for c in case_id):
            candidate = (ev_config.DEFAULT_EVIDENCE_INBOX_DIR / case_id).resolve()
            if candidate.exists() and candidate.is_dir():
                return candidate
        return None

    def save_inventory_items(self, case_id: str, items: List[Dict[str, Any]]) -> None:
        existing = self._load_case_inv(case_id)
        by_key = {(it["relative_path"], it["file_hash_sha256"]): it for it in existing}
        for item in items:
            by_key[(item["relative_path"], item["file_hash_sha256"])] = item
        self._write_case_inv(case_id, list(by_key.values()))

    def list_inventory_items(
        self,
        case_id: str,
        evidence_category: Optional[str] = None,
        scan_status: Optional[str] = None,
        duplicate_status: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        items = self._load_case_inv(case_id)
        if evidence_category:
            items = [it for it in items if it.get("evidence_category") == evidence_category]
        if scan_status:
            items = [it for it in items if it.get("scan_status") == scan_status]
        if duplicate_status:
            items = [it for it in items if it.get("duplicate_status") == duplicate_status]
        return items

    def get_inventory_item(self, file_id: str) -> Optional[Dict[str, Any]]:
        inv_dir = self.workflow_dir / "inventory"
        for p in inv_dir.glob("*.json"):
            try:
                with open(p, "r", encoding="utf-8") as handle:
                    items = json.load(handle)
                for it in items:
                    if it.get("file_id") == file_id or it.get("external_ref") == file_id:
                        return it
            except Exception:
                continue
        return None

    def update_inventory_item(self, file_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        inv_dir = self.workflow_dir / "inventory"
        for p in inv_dir.glob("*.json"):
            try:
                with open(p, "r", encoding="utf-8") as handle:
                    items = json.load(handle)
            except Exception:
                continue
            changed = False
            updated_item = None
            for idx, it in enumerate(items):
                if it.get("file_id") == file_id or it.get("external_ref") == file_id:
                    items[idx] = {**it, **updates}
                    updated_item = items[idx]
                    changed = True
                    break
            if changed:
                with open(p, "w", encoding="utf-8") as handle:
                    json.dump(items, handle, indent=2, ensure_ascii=False)
                return updated_item
        return None

    def create_import_job(self, job: Dict[str, Any]) -> None:
        p = self._job_path(job["job_id"])
        with open(p, "w", encoding="utf-8") as handle:
            json.dump(job, handle, indent=2, ensure_ascii=False)

    def update_import_job(self, job_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        p = self._job_path(job_id)
        if not p.exists():
            return None
        with open(p, "r", encoding="utf-8") as handle:
            job = json.load(handle)
        job.update(updates)
        with open(p, "w", encoding="utf-8") as handle:
            json.dump(job, handle, indent=2, ensure_ascii=False)
        return job

    def get_import_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        p = self._job_path(job_id)
        if not p.exists():
            return None
        with open(p, "r", encoding="utf-8") as handle:
            return json.load(handle)


_default_repo: Optional[EvidenceWorkflowRepository] = None


def get_workflow_repository() -> EvidenceWorkflowRepository:
    """Return the standalone JSON workflow repository instance."""
    global _default_repo
    if _default_repo is None:
        _default_repo = JsonFileWorkflowRepository()
    return _default_repo


# ==============================================================================
# Integrated PostgreSQL Repository (uses Member 1's Base & SessionLocal)
# ==============================================================================


def _try_parse_uuid(value: str | UUID | None) -> Optional[UUID]:
    if value is None:
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (ValueError, TypeError):
        return None


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.astimezone(timezone.utc).isoformat() if dt is not None else None


def _parse_iso(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    if isinstance(value, str) and value.strip():
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
        except ValueError:
            return None
    return None


class PostgresEvidenceRepository(EvidenceWorkflowRepository):
    """PostgreSQL-backed repository for Evidence Router, inventory, jobs, normalized records, and rejections."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def get_case_assigned_root(self, case_id: str) -> Optional[Path]:
        from sqlalchemy import select

        from app.cases.models import CaseFolder
        from app.integrity.paths import validate_folder_in_evidence_roots

        cid = _try_parse_uuid(case_id)
        if cid is None:
            return None
        folder = self.db.execute(
            select(CaseFolder).where(CaseFolder.case_id == cid)
        ).scalar_one_or_none()
        if folder is None:
            return None
        return validate_folder_in_evidence_roots(folder.folder_path)

    def _inv_to_dict(self, row: Any) -> Dict[str, Any]:
        return {
            "file_id": str(row.id),
            "external_ref": row.external_ref,
            "case_id": str(row.case_id),
            "scan_id": row.scan_id,
            "filename": row.filename,
            "relative_path": row.relative_path,
            "source_path": row.source_path,
            "extension": row.extension,
            "file_size_bytes": int(row.file_size_bytes),
            "detected_format": row.detected_format,
            "evidence_category": row.evidence_category,
            "file_hash_sha256": row.file_hash_sha256,
            "scan_status": row.scan_status,
            "duplicate_status": row.duplicate_status,
            "duplicate_of": str(row.duplicate_of_id) if row.duplicate_of_id else None,
            "import_status": row.import_status,
            "evidence_id": str(row.evidence_record_id) if row.evidence_record_id else None,
            "scan_notes": list(row.scan_notes or []),
            "scanned_at": _iso(row.scanned_at) or "",
        }

    def _job_to_dict(self, row: Any) -> Dict[str, Any]:
        return {
            "job_id": str(row.id),
            "external_ref": row.external_ref,
            "case_id": str(row.case_id),
            "confirmed_by_user_id": str(row.confirmed_by_user_id),
            "confirmed_by": row.confirmed_by_label,
            "confirmation_notes": row.confirmation_notes,
            "idempotency_key": row.idempotency_key,
            "column_mapping": row.column_mapping,
            "status": row.status,
            "selected_file_ids": list(row.selected_file_ids or []),
            "files_processed": row.files_processed,
            "files_pending": row.files_pending,
            "rows_read": row.rows_read,
            "rows_accepted": row.rows_accepted,
            "rows_rejected": row.rows_rejected,
            "retry_count": row.retry_count,
            "errors": list(row.errors or []),
            "warnings": list(row.warnings or []),
            "file_results": list(row.file_results or []),
            "created_at": _iso(row.created_at) or "",
            "started_at": _iso(row.started_at),
            "completed_at": _iso(row.completed_at),
            "heartbeat_at": _iso(row.heartbeat_at),
        }

    def evidence_to_dict(self, row: Any, *, reused_existing: bool = False) -> Dict[str, Any]:
        return {
            "evidence_id": str(row.id),
            "external_ref": row.external_ref,
            "case_id": str(row.case_id),
            "original_filename": row.original_filename,
            "file_size_bytes": int(row.file_size_bytes),
            "file_hash_sha256": row.file_hash_sha256,
            "detected_format": row.detected_format,
            "evidence_category": row.evidence_category,
            "parser_name": row.parser_name,
            "parser_version": row.parser_version,
            "upload_timestamp": _iso(row.ingested_at) or "",
            "processing_timestamp": _iso(row.processed_at),
            "processing_status": row.processing_status,
            "extracted_record_count": row.extracted_record_count,
            "rows_read": row.rows_read,
            "rows_accepted": row.rows_accepted,
            "rows_rejected": row.rows_rejected,
            "source_type": row.source_type,
            "warnings": list(row.warnings or []),
            "errors": list(row.errors or []),
            "duplicate_of": str(row.duplicate_of_id) if row.duplicate_of_id else None,
            "reused_existing": reused_existing,
        }

    def save_inventory_items(self, case_id: str, items: List[Dict[str, Any]]) -> None:
        from sqlalchemy import select

        from app.evidence.models import EvidenceInventoryItem

        cid = UUID(str(case_id))
        id_map: Dict[str, UUID] = {}

        # First pass: resolve/upsert rows without duplicate_of_id
        for item in items:
            raw_fid = item["file_id"]
            existing = self.db.execute(
                select(EvidenceInventoryItem).where(
                    EvidenceInventoryItem.case_id == cid,
                    EvidenceInventoryItem.relative_path == item["relative_path"],
                    EvidenceInventoryItem.file_hash_sha256 == item["file_hash_sha256"],
                )
            ).scalar_one_or_none()

            parsed_ts = _parse_iso(item.get("scanned_at")) or datetime.now(timezone.utc)
            if existing is None:
                fid_uuid = _try_parse_uuid(raw_fid) or uuid.uuid4()
                ext_ref = None if _try_parse_uuid(raw_fid) is not None else str(raw_fid)
                row = EvidenceInventoryItem(
                    id=fid_uuid,
                    external_ref=ext_ref,
                    case_id=cid,
                    scan_id=item["scan_id"],
                    filename=item["filename"],
                    relative_path=item["relative_path"],
                    source_path=item["source_path"],
                    extension=item.get("extension", ""),
                    file_size_bytes=item["file_size_bytes"],
                    file_hash_sha256=item["file_hash_sha256"],
                    detected_format=item["detected_format"],
                    evidence_category=item["evidence_category"],
                    scan_status=item["scan_status"],
                    duplicate_status=item["duplicate_status"],
                    import_status=item.get("import_status", "pending_confirmation"),
                    evidence_record_id=_try_parse_uuid(item.get("evidence_id")),
                    scan_notes=list(item.get("scan_notes") or []),
                    scanned_at=parsed_ts,
                )
                self.db.add(row)
                self.db.flush()
                id_map[str(raw_fid)] = row.id
                item["file_id"] = str(row.id)
            else:
                existing.scan_id = item["scan_id"]
                existing.source_path = item["source_path"]
                existing.detected_format = item["detected_format"]
                existing.evidence_category = item["evidence_category"]
                existing.scan_status = item["scan_status"]
                existing.duplicate_status = item["duplicate_status"]
                existing.scan_notes = list(item.get("scan_notes") or [])
                existing.scanned_at = parsed_ts
                self.db.flush()
                id_map[str(raw_fid)] = existing.id
                item["file_id"] = str(existing.id)

        # Second pass: resolve duplicate_of_id self-references
        for item in items:
            dup_ref = item.get("duplicate_of")
            if not dup_ref:
                continue
            row_id = _try_parse_uuid(item["file_id"])
            dup_uuid = id_map.get(str(dup_ref)) or _try_parse_uuid(dup_ref)
            if row_id and dup_uuid and row_id != dup_uuid:
                row = self.db.get(EvidenceInventoryItem, row_id)
                if row is not None:
                    row.duplicate_of_id = dup_uuid
        self.db.commit()

    def list_inventory_items(
        self,
        case_id: str,
        evidence_category: Optional[str] = None,
        scan_status: Optional[str] = None,
        duplicate_status: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        from sqlalchemy import select

        from app.evidence.models import EvidenceInventoryItem

        cid = _try_parse_uuid(case_id)
        if cid is None:
            return []
        stmt = select(EvidenceInventoryItem).where(EvidenceInventoryItem.case_id == cid)
        if evidence_category:
            stmt = stmt.where(EvidenceInventoryItem.evidence_category == evidence_category)
        if scan_status:
            stmt = stmt.where(EvidenceInventoryItem.scan_status == scan_status)
        if duplicate_status:
            stmt = stmt.where(EvidenceInventoryItem.duplicate_status == duplicate_status)
        rows = self.db.execute(stmt.order_by(EvidenceInventoryItem.scanned_at.asc(), EvidenceInventoryItem.relative_path.asc())).scalars().all()
        return [self._inv_to_dict(r) for r in rows]

    def get_inventory_item(self, file_id: str) -> Optional[Dict[str, Any]]:
        from sqlalchemy import select

        from app.evidence.models import EvidenceInventoryItem

        uid = _try_parse_uuid(file_id)
        if uid is not None:
            row = self.db.get(EvidenceInventoryItem, uid)
        else:
            row = self.db.execute(
                select(EvidenceInventoryItem).where(EvidenceInventoryItem.external_ref == file_id)
            ).scalar_one_or_none()
        return self._inv_to_dict(row) if row is not None else None

    def update_inventory_item(self, file_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        from sqlalchemy import select

        from app.evidence.models import EvidenceInventoryItem

        uid = _try_parse_uuid(file_id)
        row = (
            self.db.get(EvidenceInventoryItem, uid)
            if uid is not None
            else self.db.execute(
                select(EvidenceInventoryItem).where(EvidenceInventoryItem.external_ref == file_id)
            ).scalar_one_or_none()
        )
        if row is None:
            return None
        if "import_status" in updates:
            row.import_status = updates["import_status"]
        if "evidence_id" in updates:
            row.evidence_record_id = _try_parse_uuid(updates["evidence_id"])
        if "scan_notes" in updates:
            row.scan_notes = list(updates["scan_notes"] or [])
        self.db.commit()
        self.db.refresh(row)
        return self._inv_to_dict(row)

    def find_import_job_by_idempotency_key(self, case_id: UUID, idempotency_key: str) -> Optional[Dict[str, Any]]:
        from sqlalchemy import select

        from app.evidence.models import EvidenceImportJob

        row = self.db.execute(
            select(EvidenceImportJob).where(
                EvidenceImportJob.case_id == case_id,
                EvidenceImportJob.idempotency_key == idempotency_key,
            )
        ).scalar_one_or_none()
        return self._job_to_dict(row) if row is not None else None

    def create_import_job(self, job: Dict[str, Any]) -> None:
        from app.evidence.models import EvidenceImportJob

        raw_id = job["job_id"]
        job_uuid = _try_parse_uuid(raw_id) or uuid.uuid4()
        ext_ref = job.get("external_ref") or (None if _try_parse_uuid(raw_id) is not None else str(raw_id))
        row = EvidenceImportJob(
            id=job_uuid,
            external_ref=ext_ref,
            case_id=UUID(str(job["case_id"])),
            confirmed_by_user_id=UUID(str(job["confirmed_by_user_id"])),
            confirmed_by_label=job["confirmed_by"],
            confirmation_notes=job.get("confirmation_notes"),
            idempotency_key=job.get("idempotency_key"),
            column_mapping=job.get("column_mapping"),
            status=job.get("status", "queued"),
            selected_file_ids=list(job.get("selected_file_ids") or []),
            files_processed=int(job.get("files_processed", 0)),
            files_pending=int(job.get("files_pending", 0)),
            rows_read=int(job.get("rows_read", 0)),
            rows_accepted=int(job.get("rows_accepted", 0)),
            rows_rejected=int(job.get("rows_rejected", 0)),
            retry_count=int(job.get("retry_count", 0)),
            errors=list(job.get("errors") or []),
            warnings=list(job.get("warnings") or []),
            file_results=list(job.get("file_results") or []),
            created_at=_parse_iso(job.get("created_at")) or datetime.now(timezone.utc),
            started_at=_parse_iso(job.get("started_at")),
            completed_at=_parse_iso(job.get("completed_at")),
            heartbeat_at=_parse_iso(job.get("heartbeat_at")),
        )
        self.db.add(row)
        self.db.commit()
        job["job_id"] = str(row.id)

    def update_import_job(self, job_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        from sqlalchemy import select

        from app.evidence.models import EvidenceImportJob

        uid = _try_parse_uuid(job_id)
        row = (
            self.db.get(EvidenceImportJob, uid)
            if uid is not None
            else self.db.execute(
                select(EvidenceImportJob).where(EvidenceImportJob.external_ref == job_id)
            ).scalar_one_or_none()
        )
        if row is None:
            return None
        for key in (
            "status",
            "files_processed",
            "files_pending",
            "rows_read",
            "rows_accepted",
            "rows_rejected",
            "retry_count",
            "errors",
            "warnings",
            "file_results",
        ):
            if key in updates:
                setattr(row, key, updates[key])
        for ts_key in ("started_at", "completed_at", "heartbeat_at"):
            if ts_key in updates:
                setattr(row, ts_key, _parse_iso(updates[ts_key]))
        self.db.commit()
        self.db.refresh(row)
        return self._job_to_dict(row)

    def get_import_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        from sqlalchemy import select

        from app.evidence.models import EvidenceImportJob

        uid = _try_parse_uuid(job_id)
        row = (
            self.db.get(EvidenceImportJob, uid)
            if uid is not None
            else self.db.execute(
                select(EvidenceImportJob).where(EvidenceImportJob.external_ref == job_id)
            ).scalar_one_or_none()
        )
        return self._job_to_dict(row) if row is not None else None

    def recover_interrupted_jobs(self, stale_minutes: int = 30) -> int:
        """Reset stalled 'running' jobs older than `stale_minutes` back to 'failed' for safe retry."""
        from sqlalchemy import func, select

        from app.evidence.models import EvidenceImportJob

        cutoff = datetime.now(timezone.utc) - timedelta(minutes=stale_minutes)
        stale_jobs = self.db.execute(
            select(EvidenceImportJob).where(
                EvidenceImportJob.status == "running",
                func.coalesce(EvidenceImportJob.heartbeat_at, EvidenceImportJob.started_at, EvidenceImportJob.created_at) < cutoff,
            )
        ).scalars().all()
        for job in stale_jobs:
            job.status = "failed"
            errs = list(job.errors or [])
            errs.append(f"Job interrupted (no heartbeat for >{stale_minutes} min); eligible for retry.")
            job.errors = errs
            job.completed_at = datetime.now(timezone.utc)
        if stale_jobs:
            self.db.commit()
        return len(stale_jobs)

    # ---- Primary Evidence Record & Normalized/Rejected Persistence ----

    def find_primary_evidence(
        self, case_id: UUID, file_hash_sha256: str, parser_version: str
    ) -> Optional[Any]:
        from sqlalchemy import select

        from app.evidence.models import EvidenceRecord

        return self.db.execute(
            select(EvidenceRecord).where(
                EvidenceRecord.case_id == case_id,
                EvidenceRecord.file_hash_sha256 == file_hash_sha256,
                EvidenceRecord.parser_version == parser_version,
            )
        ).scalar_one_or_none()

    def get_evidence_record(self, evidence_id: str) -> Optional[Any]:
        from sqlalchemy import select

        from app.evidence.models import EvidenceRecord

        uid = _try_parse_uuid(evidence_id)
        if uid is not None:
            return self.db.get(EvidenceRecord, uid)
        return self.db.execute(
            select(EvidenceRecord).where(EvidenceRecord.external_ref == evidence_id)
        ).scalar_one_or_none()

    def list_case_evidence(self, case_id: UUID) -> List[Any]:
        from sqlalchemy import select

        from app.evidence.models import EvidenceRecord

        return list(
            self.db.execute(
                select(EvidenceRecord)
                .where(EvidenceRecord.case_id == case_id)
                .order_by(EvidenceRecord.ingested_at.desc())
            )
            .scalars()
            .all()
        )

    def upsert_evidence_with_records(
        self,
        *,
        case_id: UUID,
        uploaded_by: UUID,
        source_type: str,
        metadata: Dict[str, Any],
        adapted: AdaptedPersistencePayload,
        import_job_id: Optional[UUID] = None,
        source_relative_path: Optional[str] = None,
        source_path: Optional[str] = None,
        column_mapping: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Any, bool]:
        """Persist one primary `EvidenceRecord` per `(case_id, file_hash_sha256, parser_version)`.

        Idempotently inserts normalized and rejected rows using `ON CONFLICT DO NOTHING`.
        Returns `(record, reused_existing)`.
        """
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        from app.evidence.models import (
            EvidenceNormalizedRecord,
            EvidenceRecord,
            EvidenceRejectedRow,
        )

        existing = self.find_primary_evidence(
            case_id,
            metadata["file_hash_sha256"],
            metadata["parser_version"],
        )
        reused = existing is not None
        if existing is not None:
            ev_record = existing
        else:
            ev_record = EvidenceRecord(
                id=uuid.uuid4(),
                external_ref=metadata.get("evidence_id"),
                case_id=case_id,
                uploaded_by=uploaded_by,
                import_job_id=import_job_id,
                source_type=source_type,
                original_filename=metadata["original_filename"],
                source_relative_path=source_relative_path,
                source_path=source_path,
                stored_original_path=metadata.get("stored_original_path"),
                file_size_bytes=metadata["file_size_bytes"],
                file_hash_sha256=metadata["file_hash_sha256"],
                detected_format=metadata["detected_format"],
                evidence_category=metadata["evidence_category"],
                parser_name=metadata["parser_name"],
                parser_version=metadata["parser_version"],
                processing_status=metadata["processing_status"],
                extracted_record_count=metadata["extracted_record_count"],
                rows_read=adapted.rows_read,
                rows_accepted=adapted.rows_accepted,
                rows_rejected=adapted.rows_rejected,
                column_mapping=column_mapping,
                warnings=list(metadata.get("warnings") or []),
                errors=list(metadata.get("errors") or []),
                summary_metadata=adapted.summary_metadata,
                ingested_at=_parse_iso(metadata.get("upload_timestamp")) or datetime.now(timezone.utc),
                processed_at=_parse_iso(metadata.get("processing_timestamp")) or datetime.now(timezone.utc),
            )
            self.db.add(ev_record)
            self.db.flush()

        # Idempotent bulk insert of normalized records (retry-safe)
        if adapted.normalized_records:
            norm_values = [
                {
                    "id": uuid.uuid4(),
                    "case_id": case_id,
                    "evidence_record_id": ev_record.id,
                    "import_job_id": import_job_id,
                    "record_type": nr.record_type,
                    "source_file": nr.source_file,
                    "source_sheet": nr.source_sheet,
                    "source_row": nr.source_row,
                    "source_page": nr.source_page,
                    "source_sha256": nr.source_sha256,
                    "record_hash_sha256": nr.record_hash_sha256,
                    "event_timestamp": nr.event_timestamp,
                    "payload": nr.payload,
                    "is_valid": nr.is_valid,
                    "validation_warnings": nr.validation_warnings,
                }
                for nr in adapted.normalized_records
            ]
            stmt = pg_insert(EvidenceNormalizedRecord).values(norm_values)
            stmt = stmt.on_conflict_do_nothing(
                constraint="uq_evidence_normalized_records_norm_source_loc"
            )
            self.db.execute(stmt)

        # Idempotent bulk insert of rejected rows (retry-safe)
        if adapted.rejected_rows:
            rej_values = [
                {
                    "id": uuid.uuid4(),
                    "case_id": case_id,
                    "evidence_record_id": ev_record.id,
                    "import_job_id": import_job_id,
                    "record_type": rr.record_type,
                    "source_file": rr.source_file,
                    "source_sheet": rr.source_sheet,
                    "source_row": rr.source_row,
                    "source_page": rr.source_page,
                    "source_sha256": rr.source_sha256,
                    "error_code": rr.error_code,
                    "error_message": rr.error_message,
                    "raw_payload": rr.raw_payload,
                }
                for rr in adapted.rejected_rows
            ]
            stmt = pg_insert(EvidenceRejectedRow).values(rej_values)
            stmt = stmt.on_conflict_do_nothing(
                constraint="uq_evidence_rejected_rows_rejected_source_err"
            )
            self.db.execute(stmt)

        self.db.commit()
        self.db.refresh(ev_record)
        return ev_record, reused

    def list_normalized_records_for_case(
        self,
        case_id: UUID,
        *,
        record_types: Optional[List[str]] = None,
        evidence_record_id: Optional[UUID] = None,
    ) -> List[Dict[str, Any]]:
        from sqlalchemy import select

        from app.evidence.models import EvidenceNormalizedRecord

        stmt = select(EvidenceNormalizedRecord).where(EvidenceNormalizedRecord.case_id == case_id)
        if record_types:
            stmt = stmt.where(EvidenceNormalizedRecord.record_type.in_(record_types))
        if evidence_record_id is not None:
            stmt = stmt.where(EvidenceNormalizedRecord.evidence_record_id == evidence_record_id)
        rows = self.db.execute(stmt).scalars().all()
        return [
            {
                "id": str(r.id),
                "case_id": str(r.case_id),
                "evidence_record_id": str(r.evidence_record_id),
                "record_type": r.record_type,
                "source_file": r.source_file,
                "source_sheet": r.source_sheet,
                "source_row": r.source_row,
                "source_page": r.source_page,
                "source_sha256": r.source_sha256,
                "record_hash_sha256": r.record_hash_sha256,
                "event_timestamp": r.event_timestamp,
                "payload": r.payload,
                "is_valid": r.is_valid,
            }
            for r in rows
        ]

    def query_normalized_records_for_case(
        self,
        case_id: UUID,
        *,
        record_type: Optional[str] = None,
        evidence_file_id: Optional[UUID] = None,
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Tuple[List[Dict[str, Any]], int]:
        """Query normalized records with SQL-level filtering, independent total count, and pagination."""
        from sqlalchemy import func, select

        from app.evidence.models import EvidenceNormalizedRecord

        filters = [EvidenceNormalizedRecord.case_id == case_id]
        if record_type is not None:
            filters.append(EvidenceNormalizedRecord.record_type == record_type)
        if evidence_file_id is not None:
            filters.append(EvidenceNormalizedRecord.evidence_record_id == evidence_file_id)
        if start_time is not None:
            filters.append(EvidenceNormalizedRecord.event_timestamp >= start_time)
        if end_time is not None:
            filters.append(EvidenceNormalizedRecord.event_timestamp <= end_time)

        total = int(
            self.db.execute(
                select(func.count(EvidenceNormalizedRecord.id)).where(*filters)
            ).scalar_one()
        )
        rows = (
            self.db.execute(
                select(EvidenceNormalizedRecord)
                .where(*filters)
                .order_by(
                    EvidenceNormalizedRecord.event_timestamp.asc().nullslast(),
                    EvidenceNormalizedRecord.source_file.asc(),
                    EvidenceNormalizedRecord.source_sheet.asc().nullslast(),
                    EvidenceNormalizedRecord.source_page.asc().nullslast(),
                    EvidenceNormalizedRecord.source_row.asc().nullslast(),
                    EvidenceNormalizedRecord.id.asc(),
                )
                .limit(limit)
                .offset(offset)
            )
            .scalars()
            .all()
        )
        items = [
            {
                "record_id": str(r.id),
                "evidence_record_id": str(r.evidence_record_id),
                "evidence_file_id": str(r.evidence_record_id),
                "record_type": r.record_type,
                "source_file": r.source_file,
                "source_sheet": r.source_sheet,
                "source_page": r.source_page,
                "source_row": r.source_row,
                "source_sha256": r.source_sha256,
                "record_hash_sha256": r.record_hash_sha256,
                "event_timestamp": _iso(r.event_timestamp),
                "payload": r.payload,
                "is_valid": r.is_valid,
            }
            for r in rows
        ]
        return items, total

    def list_rejected_rows(
        self,
        *,
        evidence_record_id: Optional[UUID] = None,
        case_id: Optional[UUID] = None,
    ) -> List[Dict[str, Any]]:
        from sqlalchemy import select

        from app.evidence.models import EvidenceRejectedRow

        stmt = select(EvidenceRejectedRow)
        if evidence_record_id is not None:
            stmt = stmt.where(EvidenceRejectedRow.evidence_record_id == evidence_record_id)
        if case_id is not None:
            stmt = stmt.where(EvidenceRejectedRow.case_id == case_id)
        rows = self.db.execute(
            stmt.order_by(
                EvidenceRejectedRow.source_sheet.asc().nullslast(),
                EvidenceRejectedRow.source_page.asc().nullslast(),
                EvidenceRejectedRow.source_row.asc().nullslast(),
                EvidenceRejectedRow.created_at.asc(),
            )
        ).scalars().all()
        return [
            {
                "id": str(r.id),
                "evidence_record_id": str(r.evidence_record_id),
                "record_type": r.record_type,
                "source_file": r.source_file,
                "source_sheet": r.source_sheet,
                "source_page": r.source_page,
                "source_row": r.source_row,
                "source_sha256": r.source_sha256,
                "error_code": r.error_code,
                "error_message": r.error_message,
                "raw_payload": dict(r.raw_payload or {}),
                "created_at": _iso(r.created_at),
            }
            for r in rows
        ]

    def list_authorized_other_cases(
        self, actor: Any, exclude_case_id: UUID
    ) -> List[Tuple[UUID, str]]:
        """Return `(case_id, crime_number)` pairs for OTHER cases the actor is authorized to view."""
        from sqlalchemy import or_, select

        from app.cases.models import Case, CaseAccess

        stmt = select(Case.id, Case.crime_number).where(Case.id != exclude_case_id)
        if actor.role != "admin":
            granted = select(CaseAccess.case_id).where(CaseAccess.user_id == actor.id)
            stmt = stmt.where(or_(Case.created_by == actor.id, Case.id.in_(granted)))
        return [(row[0], row[1]) for row in self.db.execute(stmt).all()]
