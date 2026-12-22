"""Repository abstraction for Member 3 AI Intelligence Module.

- `PostgresAIRepository` integrates directly with Member 1's SQLAlchemy session,
  `Case`, `CaseAccess`, `AuditEvent`, and Member 2's `PostgresEvidenceRepository`.
- `InMemoryAIRepository` provides an identical, strictly case-isolated interface
  for offline testing without requiring a running PostgreSQL server.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any
from uuid import UUID
import uuid

from app.core.security import utc_now


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc).isoformat()
    return dt.astimezone(timezone.utc).isoformat()


class AIRepository(ABC):
    """Data-access contract for AI chat, summaries, plans, documents, and evidence reads."""

    # ---- Evidence & authorized case reads (delegates to Member 2) ----
    @abstractmethod
    def get_case_info(self, case_id: UUID) -> dict[str, Any] | None:
        """Return basic case metadata or None if case does not exist."""

    @abstractmethod
    def list_evidence_files(self, case_id: UUID) -> list[dict[str, Any]]:
        """List parent evidence file metadata records for `case_id`."""

    @abstractmethod
    def list_normalized_records(
        self,
        case_id: UUID,
        *,
        record_types: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """List normalized evidence records belonging strictly to `case_id`."""

    @abstractmethod
    def query_normalized_records(
        self,
        case_id: UUID,
        *,
        record_type: str | None = None,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        """Paginated normalized evidence query strictly scoped to `case_id`."""

    @abstractmethod
    def list_authorized_other_cases(
        self, actor: Any, exclude_case_id: UUID
    ) -> list[tuple[UUID, str]]:
        """Return `(case_id, crime_number)` for other cases `actor` may view."""

    # ---- Model session tracking ----
    @abstractmethod
    def log_model_session(
        self,
        *,
        case_id: UUID | None,
        user_id: UUID | None,
        provider: str,
        model_name: str,
        purpose: str,
        status: str,
        latency_ms: int | None = None,
        error_code: str | None = None,
    ) -> dict[str, Any]:
        """Record local LLM invocation metadata."""

    # ---- Chat sessions & messages ----
    @abstractmethod
    def create_chat_session(
        self, *, case_id: UUID, created_by: UUID, title: str, language: str
    ) -> dict[str, Any]:
        """Create a case-scoped chat session."""

    @abstractmethod
    def get_chat_session(self, session_id: UUID) -> dict[str, Any] | None:
        """Fetch a chat session by ID."""

    @abstractmethod
    def list_chat_sessions(self, case_id: UUID) -> list[dict[str, Any]]:
        """List chat sessions for a case."""

    @abstractmethod
    def add_chat_message(
        self,
        *,
        session_id: UUID,
        case_id: UUID,
        user_id: UUID | None,
        role: str,
        content: str,
        language: str,
        tool_name: str | None = None,
        tool_args: dict[str, Any] | None = None,
        tool_result_summary: dict[str, Any] | None = None,
        citations: list[dict[str, Any]] | None = None,
        grounding_status: str = "not_applicable",
        model_name: str | None = None,
    ) -> dict[str, Any]:
        """Persist a chat message inside a case-scoped session."""

    @abstractmethod
    def list_chat_messages(self, session_id: UUID) -> list[dict[str, Any]]:
        """Return chronological messages for a chat session."""

    # ---- Summaries ----
    @abstractmethod
    def save_summary(
        self,
        *,
        case_id: UUID,
        created_by: UUID,
        summary_json: dict[str, Any],
        citations: list[dict[str, Any]],
        grounding_status: str,
        evidence_fingerprint: str,
    ) -> dict[str, Any]:
        """Persist an evidence-grounded case summary."""

    @abstractmethod
    def list_summaries(self, case_id: UUID) -> list[dict[str, Any]]:
        """List saved summaries for a case."""

    # ---- Versioned investigation plans ----
    @abstractmethod
    def list_plans(self, case_id: UUID) -> list[dict[str, Any]]:
        """List all plan versions (newest first) including steps and changes."""

    @abstractmethod
    def get_plan(self, plan_id: UUID) -> dict[str, Any] | None:
        """Fetch a single plan version with steps and changes."""

    @abstractmethod
    def get_active_plan(self, case_id: UUID) -> dict[str, Any] | None:
        """Fetch the currently active plan version for a case."""

    @abstractmethod
    def create_plan_version(
        self,
        *,
        case_id: UUID,
        created_by: UUID,
        trigger_reason: str,
        evidence_fingerprint: str,
        summary: str,
        steps: list[dict[str, Any]],
        changes: list[dict[str, Any]],
        previous_plan_id: UUID | None = None,
    ) -> dict[str, Any]:
        """Atomically create a new plan version, superseding prior active plan without deleting it."""

    @abstractmethod
    def get_plan_step(self, plan_id: UUID, step_id: UUID) -> dict[str, Any] | None:
        """Fetch a specific step belonging to `plan_id`."""

    @abstractmethod
    def update_plan_step_decision(
        self,
        *,
        plan_id: UUID,
        step_id: UUID,
        status: str,
        officer_decision: str,
        decided_by: UUID,
    ) -> dict[str, Any]:
        """Record an officer's decision on a plan step."""

    # ---- Generated documents ----
    @abstractmethod
    def save_generated_document(
        self,
        *,
        case_id: UUID,
        created_by: UUID,
        document_type: str,
        format: str,
        version: int,
        filename: str,
        storage_path: str,
        sha256: str,
        size_bytes: int,
        metadata_json: dict[str, Any],
    ) -> dict[str, Any]:
        """Persist metadata for a generated PDF/DOCX report."""

    @abstractmethod
    def list_generated_documents(self, case_id: UUID) -> list[dict[str, Any]]:
        """List generated documents for a case."""

    @abstractmethod
    def get_generated_document(self, document_id: UUID) -> dict[str, Any] | None:
        """Fetch a generated document metadata record by ID."""

    # ---- Audit helper ----
    @abstractmethod
    def audit(
        self,
        *,
        user_id: UUID | None,
        case_id: UUID | None,
        event_type: str,
        details: dict[str, Any],
        source_reference: str,
    ) -> None:
        """Record an audit event."""


class PostgresAIRepository(AIRepository):
    """Production PostgreSQL repository integrating Member 1 and Member 2 services."""

    def __init__(self, db: Any) -> None:
        self.db = db
        from app.evidence.repository import PostgresEvidenceRepository

        self._evidence_repo = PostgresEvidenceRepository(db)

    def get_case_info(self, case_id: UUID) -> dict[str, Any] | None:
        from app.cases.models import Case

        case = self.db.get(Case, case_id)
        if case is None:
            return None
        return {
            "id": str(case.id),
            "crime_number": case.crime_number,
            "crime_date": _iso(case.crime_date),
            "police_station": case.police_station,
            "district": case.district,
            "description": case.description,
            "status": case.status,
        }

    def list_evidence_files(self, case_id: UUID) -> list[dict[str, Any]]:
        rows = self._evidence_repo.list_case_evidence(case_id)
        return [self._evidence_repo.evidence_to_dict(r) for r in rows]

    def list_normalized_records(
        self,
        case_id: UUID,
        *,
        record_types: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        return self._evidence_repo.list_normalized_records_for_case(
            case_id, record_types=record_types
        )

    def query_normalized_records(
        self,
        case_id: UUID,
        *,
        record_type: str | None = None,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        return self._evidence_repo.query_normalized_records_for_case(
            case_id,
            record_type=record_type,
            start_time=start_time,
            end_time=end_time,
            limit=limit,
            offset=offset,
        )

    def list_authorized_other_cases(
        self, actor: Any, exclude_case_id: UUID
    ) -> list[tuple[UUID, str]]:
        return self._evidence_repo.list_authorized_other_cases(
            actor, exclude_case_id=exclude_case_id
        )

    def log_model_session(
        self,
        *,
        case_id: UUID | None,
        user_id: UUID | None,
        provider: str,
        model_name: str,
        purpose: str,
        status: str,
        latency_ms: int | None = None,
        error_code: str | None = None,
    ) -> dict[str, Any]:
        from app.ai.models import ModelSession

        row = ModelSession(
            case_id=case_id,
            user_id=user_id,
            provider=provider,
            model_name=model_name,
            purpose=purpose,
            status=status,
            latency_ms=latency_ms,
            error_code=error_code,
        )
        self.db.add(row)
        self.db.commit()
        self.db.refresh(row)
        return {"id": str(row.id), "status": row.status}

    @staticmethod
    def _session_dict(row: Any) -> dict[str, Any]:
        return {
            "id": str(row.id),
            "case_id": str(row.case_id),
            "created_by": str(row.created_by),
            "title": row.title,
            "language": row.language,
            "created_at": _iso(row.created_at) or "",
            "updated_at": _iso(row.updated_at) or "",
        }

    @staticmethod
    def _msg_dict(row: Any) -> dict[str, Any]:
        return {
            "id": str(row.id),
            "session_id": str(row.session_id),
            "case_id": str(row.case_id),
            "role": row.role,
            "content": row.content,
            "language": row.language,
            "tool_name": row.tool_name,
            "tool_args": row.tool_args,
            "citations": list(row.citations or []),
            "grounding_status": row.grounding_status,
            "model_name": row.model_name,
            "created_at": _iso(row.created_at) or "",
        }

    def create_chat_session(
        self, *, case_id: UUID, created_by: UUID, title: str, language: str
    ) -> dict[str, Any]:
        from app.ai.models import ChatSession

        row = ChatSession(
            case_id=case_id,
            created_by=created_by,
            title=title[:200],
            language=language[:20],
        )
        self.db.add(row)
        self.db.commit()
        self.db.refresh(row)
        return self._session_dict(row)

    def get_chat_session(self, session_id: UUID) -> dict[str, Any] | None:
        from app.ai.models import ChatSession

        row = self.db.get(ChatSession, session_id)
        return self._session_dict(row) if row is not None else None

    def list_chat_sessions(self, case_id: UUID) -> list[dict[str, Any]]:
        from sqlalchemy import select

        from app.ai.models import ChatSession

        rows = (
            self.db.execute(
                select(ChatSession)
                .where(ChatSession.case_id == case_id)
                .order_by(ChatSession.updated_at.desc())
            )
            .scalars()
            .all()
        )
        return [self._session_dict(r) for r in rows]

    def add_chat_message(
        self,
        *,
        session_id: UUID,
        case_id: UUID,
        user_id: UUID | None,
        role: str,
        content: str,
        language: str,
        tool_name: str | None = None,
        tool_args: dict[str, Any] | None = None,
        tool_result_summary: dict[str, Any] | None = None,
        citations: list[dict[str, Any]] | None = None,
        grounding_status: str = "not_applicable",
        model_name: str | None = None,
    ) -> dict[str, Any]:
        from app.ai.models import ChatMessage, ChatSession

        msg = ChatMessage(
            session_id=session_id,
            case_id=case_id,
            user_id=user_id,
            role=role,
            content=content,
            language=language[:20],
            tool_name=tool_name,
            tool_args=tool_args,
            tool_result_summary=tool_result_summary,
            citations=list(citations or []),
            grounding_status=grounding_status,
            model_name=model_name,
        )
        self.db.add(msg)
        session_row = self.db.get(ChatSession, session_id)
        if session_row is not None:
            session_row.updated_at = utc_now()
        self.db.commit()
        self.db.refresh(msg)
        return self._msg_dict(msg)

    def list_chat_messages(self, session_id: UUID) -> list[dict[str, Any]]:
        from sqlalchemy import select

        from app.ai.models import ChatMessage

        rows = (
            self.db.execute(
                select(ChatMessage)
                .where(ChatMessage.session_id == session_id)
                .order_by(ChatMessage.created_at.asc())
            )
            .scalars()
            .all()
        )
        return [self._msg_dict(r) for r in rows]

    @staticmethod
    def _summary_dict(row: Any) -> dict[str, Any]:
        return {
            "summary_id": str(row.id),
            "case_id": str(row.case_id),
            "evidence_fingerprint": row.evidence_fingerprint,
            "grounding_status": row.grounding_status,
            **(row.summary_json or {}),
            "citations": list(row.citations or []),
            "created_at": _iso(row.created_at) or "",
        }

    def save_summary(
        self,
        *,
        case_id: UUID,
        created_by: UUID,
        summary_json: dict[str, Any],
        citations: list[dict[str, Any]],
        grounding_status: str,
        evidence_fingerprint: str,
    ) -> dict[str, Any]:
        from app.ai.models import ChatSummary

        row = ChatSummary(
            case_id=case_id,
            created_by=created_by,
            summary_json=summary_json,
            citations=citations,
            grounding_status=grounding_status,
            evidence_fingerprint=evidence_fingerprint,
        )
        self.db.add(row)
        self.db.commit()
        self.db.refresh(row)
        return self._summary_dict(row)

    def list_summaries(self, case_id: UUID) -> list[dict[str, Any]]:
        from sqlalchemy import select

        from app.ai.models import ChatSummary

        rows = (
            self.db.execute(
                select(ChatSummary)
                .where(ChatSummary.case_id == case_id)
                .order_by(ChatSummary.created_at.desc())
            )
            .scalars()
            .all()
        )
        return [self._summary_dict(r) for r in rows]

    @staticmethod
    def _step_dict(row: Any) -> dict[str, Any]:
        return {
            "id": str(row.id),
            "plan_id": str(row.plan_id),
            "case_id": str(row.case_id),
            "step_order": row.step_order,
            "title": row.title,
            "description": row.description,
            "rationale": row.rationale,
            "priority": row.priority,
            "prerequisites": list(row.prerequisites or []),
            "citations": list(row.citations or []),
            "status": row.status,
            "officer_decision": row.officer_decision,
            "decided_by": str(row.decided_by) if row.decided_by else None,
            "decided_at": _iso(row.decided_at),
        }

    @staticmethod
    def _change_dict(row: Any) -> dict[str, Any]:
        return {
            "id": str(row.id),
            "plan_id": str(row.plan_id),
            "previous_plan_id": str(row.previous_plan_id) if row.previous_plan_id else None,
            "change_type": row.change_type,
            "reason": row.reason,
            "details": dict(row.details or {}),
            "created_at": _iso(row.created_at) or "",
        }

    def _hydrate_plan(self, row: Any) -> dict[str, Any]:
        from sqlalchemy import select

        from app.ai.models import PlanChange, PlanStep

        steps = (
            self.db.execute(
                select(PlanStep)
                .where(PlanStep.plan_id == row.id)
                .order_by(PlanStep.step_order.asc())
            )
            .scalars()
            .all()
        )
        changes = (
            self.db.execute(
                select(PlanChange)
                .where(PlanChange.plan_id == row.id)
                .order_by(PlanChange.created_at.asc())
            )
            .scalars()
            .all()
        )
        return {
            "id": str(row.id),
            "case_id": str(row.case_id),
            "version": row.version,
            "parent_plan_id": str(row.parent_plan_id) if row.parent_plan_id else None,
            "status": row.status,
            "trigger_reason": row.trigger_reason,
            "evidence_fingerprint": row.evidence_fingerprint,
            "summary": row.summary,
            "created_by": str(row.created_by),
            "created_at": _iso(row.created_at) or "",
            "steps": [self._step_dict(s) for s in steps],
            "changes": [self._change_dict(c) for c in changes],
        }

    def list_plans(self, case_id: UUID) -> list[dict[str, Any]]:
        from sqlalchemy import select

        from app.ai.models import InvestigationPlan

        rows = (
            self.db.execute(
                select(InvestigationPlan)
                .where(InvestigationPlan.case_id == case_id)
                .order_by(InvestigationPlan.version.desc())
            )
            .scalars()
            .all()
        )
        return [self._hydrate_plan(r) for r in rows]

    def get_plan(self, plan_id: UUID) -> dict[str, Any] | None:
        from app.ai.models import InvestigationPlan

        row = self.db.get(InvestigationPlan, plan_id)
        return self._hydrate_plan(row) if row is not None else None

    def get_active_plan(self, case_id: UUID) -> dict[str, Any] | None:
        from sqlalchemy import select

        from app.ai.models import InvestigationPlan

        row = self.db.execute(
            select(InvestigationPlan)
            .where(
                InvestigationPlan.case_id == case_id,
                InvestigationPlan.status == "active",
            )
            .order_by(InvestigationPlan.version.desc())
            .limit(1)
        ).scalar_one_or_none()
        return self._hydrate_plan(row) if row is not None else None

    def create_plan_version(
        self,
        *,
        case_id: UUID,
        created_by: UUID,
        trigger_reason: str,
        evidence_fingerprint: str,
        summary: str,
        steps: list[dict[str, Any]],
        changes: list[dict[str, Any]],
        previous_plan_id: UUID | None = None,
    ) -> dict[str, Any]:
        from sqlalchemy import func, select

        from app.ai.models import InvestigationPlan, PlanChange, PlanStep

        max_ver = int(
            self.db.execute(
                select(func.coalesce(func.max(InvestigationPlan.version), 0)).where(
                    InvestigationPlan.case_id == case_id
                )
            ).scalar_one()
        )
        if previous_plan_id is not None:
            prev = self.db.get(InvestigationPlan, previous_plan_id)
            if prev is not None and prev.status == "active":
                prev.status = "superseded"

        plan = InvestigationPlan(
            case_id=case_id,
            version=max_ver + 1,
            parent_plan_id=previous_plan_id,
            status="active",
            trigger_reason=trigger_reason,
            evidence_fingerprint=evidence_fingerprint,
            summary=summary,
            created_by=created_by,
        )
        self.db.add(plan)
        self.db.flush()

        for idx, step in enumerate(steps, start=1):
            self.db.add(
                PlanStep(
                    plan_id=plan.id,
                    case_id=case_id,
                    step_order=idx,
                    title=step["title"][:200],
                    description=step["description"],
                    rationale=step["rationale"],
                    priority=step["priority"],
                    prerequisites=list(step.get("prerequisites") or []),
                    citations=list(step.get("citations") or []),
                    status=step.get("status", "Proposed"),
                    officer_decision=step.get("officer_decision"),
                    decided_by=UUID(step["decided_by"]) if step.get("decided_by") else None,
                    decided_at=datetime.fromisoformat(step["decided_at"])
                    if isinstance(step.get("decided_at"), str)
                    else step.get("decided_at"),
                )
            )

        for ch in changes:
            self.db.add(
                PlanChange(
                    plan_id=plan.id,
                    previous_plan_id=previous_plan_id,
                    case_id=case_id,
                    change_type=ch["change_type"],
                    reason=ch["reason"],
                    details=dict(ch.get("details") or {}),
                )
            )

        self.db.commit()
        self.db.refresh(plan)
        return self._hydrate_plan(plan)

    def get_plan_step(self, plan_id: UUID, step_id: UUID) -> dict[str, Any] | None:
        from sqlalchemy import select

        from app.ai.models import PlanStep

        row = self.db.execute(
            select(PlanStep).where(PlanStep.id == step_id, PlanStep.plan_id == plan_id)
        ).scalar_one_or_none()
        return self._step_dict(row) if row is not None else None

    def update_plan_step_decision(
        self,
        *,
        plan_id: UUID,
        step_id: UUID,
        status: str,
        officer_decision: str,
        decided_by: UUID,
    ) -> dict[str, Any]:
        from sqlalchemy import select

        from app.ai.models import PlanStep

        row = self.db.execute(
            select(PlanStep).where(PlanStep.id == step_id, PlanStep.plan_id == plan_id)
        ).scalar_one()
        row.status = status
        row.officer_decision = officer_decision
        row.decided_by = decided_by
        row.decided_at = utc_now()
        row.updated_at = utc_now()
        self.db.commit()
        self.db.refresh(row)
        return self._step_dict(row)

    @staticmethod
    def _doc_dict(row: Any) -> dict[str, Any]:
        return {
            "id": str(row.id),
            "case_id": str(row.case_id),
            "created_by": str(row.created_by),
            "document_type": row.document_type,
            "format": row.format,
            "version": row.version,
            "filename": row.filename,
            "storage_path": row.storage_path,
            "sha256": row.sha256,
            "size_bytes": int(row.size_bytes),
            "metadata_json": dict(row.metadata_json or {}),
            "created_at": _iso(row.created_at) or "",
        }

    def save_generated_document(
        self,
        *,
        case_id: UUID,
        created_by: UUID,
        document_type: str,
        format: str,
        version: int,
        filename: str,
        storage_path: str,
        sha256: str,
        size_bytes: int,
        metadata_json: dict[str, Any],
    ) -> dict[str, Any]:
        from app.ai.models import GeneratedDocument

        row = GeneratedDocument(
            case_id=case_id,
            created_by=created_by,
            document_type=document_type,
            format=format,
            version=version,
            filename=filename,
            storage_path=storage_path,
            sha256=sha256,
            size_bytes=size_bytes,
            metadata_json=metadata_json,
        )
        self.db.add(row)
        self.db.commit()
        self.db.refresh(row)
        return self._doc_dict(row)

    def list_generated_documents(self, case_id: UUID) -> list[dict[str, Any]]:
        from sqlalchemy import select

        from app.ai.models import GeneratedDocument

        rows = (
            self.db.execute(
                select(GeneratedDocument)
                .where(GeneratedDocument.case_id == case_id)
                .order_by(GeneratedDocument.created_at.desc())
            )
            .scalars()
            .all()
        )
        return [self._doc_dict(r) for r in rows]

    def get_generated_document(self, document_id: UUID) -> dict[str, Any] | None:
        from app.ai.models import GeneratedDocument

        row = self.db.get(GeneratedDocument, document_id)
        return self._doc_dict(row) if row is not None else None

    def audit(
        self,
        *,
        user_id: UUID | None,
        case_id: UUID | None,
        event_type: str,
        details: dict[str, Any],
        source_reference: str,
    ) -> None:
        from app.audit.service import log_event

        log_event(
            self.db,
            user_id=user_id,
            case_id=case_id,
            event_type=event_type,
            details=details,
            source_reference=source_reference,
            commit=True,
        )


class InMemoryAIRepository(AIRepository):
    """Offline, strictly case-isolated in-memory repository for unit/integration tests."""

    def __init__(self) -> None:
        self.cases: dict[str, dict[str, Any]] = {}
        self.case_access: dict[tuple[str, str], str] = {}  # (case_id, user_id) -> permission
        self.evidence_files: dict[str, list[dict[str, Any]]] = {}
        self.records: dict[str, list[dict[str, Any]]] = {}
        self.model_sessions: list[dict[str, Any]] = []
        self.sessions: dict[str, dict[str, Any]] = {}
        self.messages: dict[str, list[dict[str, Any]]] = {}
        self.summaries: dict[str, list[dict[str, Any]]] = {}
        self.plans: dict[str, dict[str, Any]] = {}
        self.documents: dict[str, dict[str, Any]] = {}
        self.audit_events: list[dict[str, Any]] = []

    def seed_case(
        self,
        *,
        case_id: UUID,
        crime_number: str,
        created_by: UUID,
        police_station: str = "Cyber Crime PS",
        district: str = "Chennai",
        description: str = "Synthetic investigation case",
        status: str = "open",
    ) -> None:
        self.cases[str(case_id)] = {
            "id": str(case_id),
            "crime_number": crime_number,
            "crime_date": utc_now().isoformat(),
            "police_station": police_station,
            "district": district,
            "description": description,
            "status": status,
            "created_by": str(created_by),
        }

    def grant_access(self, case_id: UUID, user_id: UUID, permission: str = "view") -> None:
        self.case_access[(str(case_id), str(user_id))] = permission

    def add_evidence_file(self, case_id: UUID, meta: dict[str, Any]) -> None:
        self.evidence_files.setdefault(str(case_id), []).append(dict(meta))

    def add_normalized_record(self, case_id: UUID, rec: dict[str, Any]) -> None:
        self.records.setdefault(str(case_id), []).append(dict(rec))

    def get_case_info(self, case_id: UUID) -> dict[str, Any] | None:
        return self.cases.get(str(case_id))

    def list_evidence_files(self, case_id: UUID) -> list[dict[str, Any]]:
        return list(self.evidence_files.get(str(case_id), []))

    def list_normalized_records(
        self,
        case_id: UUID,
        *,
        record_types: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        rows = self.records.get(str(case_id), [])
        if record_types:
            allowed = set(record_types)
            rows = [r for r in rows if r.get("record_type") in allowed]
        return [dict(r) for r in rows]

    def query_normalized_records(
        self,
        case_id: UUID,
        *,
        record_type: str | None = None,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        rows = self.records.get(str(case_id), [])
        if record_type is not None:
            rows = [r for r in rows if r.get("record_type") == record_type]
        if start_time is not None:
            rows = [
                r
                for r in rows
                if isinstance(r.get("event_timestamp"), datetime)
                and r["event_timestamp"] >= start_time
            ]
        if end_time is not None:
            rows = [
                r
                for r in rows
                if isinstance(r.get("event_timestamp"), datetime)
                and r["event_timestamp"] <= end_time
            ]
        total = len(rows)
        page = rows[offset : offset + limit]
        items = [
            {
                "record_id": str(r.get("id", "")),
                "evidence_record_id": str(r.get("evidence_record_id", "")),
                "evidence_file_id": str(r.get("evidence_record_id", "")),
                "record_type": r.get("record_type", ""),
                "source_file": r.get("source_file", ""),
                "source_sheet": r.get("source_sheet"),
                "source_page": r.get("source_page"),
                "source_row": r.get("source_row"),
                "source_sha256": r.get("source_sha256", ""),
                "record_hash_sha256": r.get("record_hash_sha256", ""),
                "event_timestamp": _iso(r["event_timestamp"])
                if isinstance(r.get("event_timestamp"), datetime)
                else r.get("event_timestamp"),
                "payload": r.get("payload") or {},
                "is_valid": r.get("is_valid", True),
            }
            for r in page
        ]
        return items, total

    def list_authorized_other_cases(
        self, actor: Any, exclude_case_id: UUID
    ) -> list[tuple[UUID, str]]:
        out: list[tuple[UUID, str]] = []
        actor_id = str(actor.id)
        for cid, info in self.cases.items():
            if cid == str(exclude_case_id):
                continue
            if (
                actor.role == "admin"
                or info.get("created_by") == actor_id
                or (cid, actor_id) in self.case_access
            ):
                out.append((UUID(cid), info["crime_number"]))
        return out

    def log_model_session(
        self,
        *,
        case_id: UUID | None,
        user_id: UUID | None,
        provider: str,
        model_name: str,
        purpose: str,
        status: str,
        latency_ms: int | None = None,
        error_code: str | None = None,
    ) -> dict[str, Any]:
        entry = {
            "id": str(uuid.uuid4()),
            "case_id": str(case_id) if case_id else None,
            "user_id": str(user_id) if user_id else None,
            "provider": provider,
            "model_name": model_name,
            "purpose": purpose,
            "status": status,
            "latency_ms": latency_ms,
            "error_code": error_code,
            "created_at": utc_now().isoformat(),
        }
        self.model_sessions.append(entry)
        return entry

    def create_chat_session(
        self, *, case_id: UUID, created_by: UUID, title: str, language: str
    ) -> dict[str, Any]:
        sid = str(uuid.uuid4())
        now = utc_now().isoformat()
        sess = {
            "id": sid,
            "case_id": str(case_id),
            "created_by": str(created_by),
            "title": title[:200],
            "language": language[:20],
            "created_at": now,
            "updated_at": now,
        }
        self.sessions[sid] = sess
        self.messages[sid] = []
        return dict(sess)

    def get_chat_session(self, session_id: UUID) -> dict[str, Any] | None:
        s = self.sessions.get(str(session_id))
        return dict(s) if s is not None else None

    def list_chat_sessions(self, case_id: UUID) -> list[dict[str, Any]]:
        return [
            dict(s)
            for s in self.sessions.values()
            if s["case_id"] == str(case_id)
        ]

    def add_chat_message(
        self,
        *,
        session_id: UUID,
        case_id: UUID,
        user_id: UUID | None,
        role: str,
        content: str,
        language: str,
        tool_name: str | None = None,
        tool_args: dict[str, Any] | None = None,
        tool_result_summary: dict[str, Any] | None = None,
        citations: list[dict[str, Any]] | None = None,
        grounding_status: str = "not_applicable",
        model_name: str | None = None,
    ) -> dict[str, Any]:
        now = utc_now().isoformat()
        msg = {
            "id": str(uuid.uuid4()),
            "session_id": str(session_id),
            "case_id": str(case_id),
            "role": role,
            "content": content,
            "language": language[:20],
            "tool_name": tool_name,
            "tool_args": tool_args,
            "tool_result_summary": tool_result_summary,
            "citations": list(citations or []),
            "grounding_status": grounding_status,
            "model_name": model_name,
            "created_at": now,
        }
        self.messages.setdefault(str(session_id), []).append(msg)
        if str(session_id) in self.sessions:
            self.sessions[str(session_id)]["updated_at"] = now
        return dict(msg)

    def list_chat_messages(self, session_id: UUID) -> list[dict[str, Any]]:
        return [dict(m) for m in self.messages.get(str(session_id), [])]

    def save_summary(
        self,
        *,
        case_id: UUID,
        created_by: UUID,
        summary_json: dict[str, Any],
        citations: list[dict[str, Any]],
        grounding_status: str,
        evidence_fingerprint: str,
    ) -> dict[str, Any]:
        del created_by
        entry = {
            "summary_id": str(uuid.uuid4()),
            "case_id": str(case_id),
            "evidence_fingerprint": evidence_fingerprint,
            "grounding_status": grounding_status,
            **summary_json,
            "citations": list(citations),
            "created_at": utc_now().isoformat(),
        }
        self.summaries.setdefault(str(case_id), []).insert(0, entry)
        return dict(entry)

    def list_summaries(self, case_id: UUID) -> list[dict[str, Any]]:
        return [dict(s) for s in self.summaries.get(str(case_id), [])]

    def list_plans(self, case_id: UUID) -> list[dict[str, Any]]:
        plans = [p for p in self.plans.values() if p["case_id"] == str(case_id)]
        plans.sort(key=lambda p: p["version"], reverse=True)
        return [dict(p) for p in plans]

    def get_plan(self, plan_id: UUID) -> dict[str, Any] | None:
        p = self.plans.get(str(plan_id))
        return dict(p) if p is not None else None

    def get_active_plan(self, case_id: UUID) -> dict[str, Any] | None:
        for p in self.list_plans(case_id):
            if p["status"] == "active":
                return p
        return None

    def create_plan_version(
        self,
        *,
        case_id: UUID,
        created_by: UUID,
        trigger_reason: str,
        evidence_fingerprint: str,
        summary: str,
        steps: list[dict[str, Any]],
        changes: list[dict[str, Any]],
        previous_plan_id: UUID | None = None,
    ) -> dict[str, Any]:
        existing = self.list_plans(case_id)
        next_version = (max((p["version"] for p in existing), default=0)) + 1
        if previous_plan_id is not None and str(previous_plan_id) in self.plans:
            if self.plans[str(previous_plan_id)]["status"] == "active":
                self.plans[str(previous_plan_id)]["status"] = "superseded"

        pid = str(uuid.uuid4())
        now = utc_now().isoformat()
        step_dicts = [
            {
                "id": str(uuid.uuid4()),
                "plan_id": pid,
                "case_id": str(case_id),
                "step_order": idx,
                "title": s["title"][:200],
                "description": s["description"],
                "rationale": s["rationale"],
                "priority": s["priority"],
                "prerequisites": list(s.get("prerequisites") or []),
                "citations": list(s.get("citations") or []),
                "status": s.get("status", "Proposed"),
                "officer_decision": s.get("officer_decision"),
                "decided_by": s.get("decided_by"),
                "decided_at": s.get("decided_at"),
            }
            for idx, s in enumerate(steps, start=1)
        ]
        change_dicts = [
            {
                "id": str(uuid.uuid4()),
                "plan_id": pid,
                "previous_plan_id": str(previous_plan_id) if previous_plan_id else None,
                "change_type": ch["change_type"],
                "reason": ch["reason"],
                "details": dict(ch.get("details") or {}),
                "created_at": now,
            }
            for ch in changes
        ]
        plan = {
            "id": pid,
            "case_id": str(case_id),
            "version": next_version,
            "parent_plan_id": str(previous_plan_id) if previous_plan_id else None,
            "status": "active",
            "trigger_reason": trigger_reason,
            "evidence_fingerprint": evidence_fingerprint,
            "summary": summary,
            "created_by": str(created_by),
            "created_at": now,
            "steps": step_dicts,
            "changes": change_dicts,
        }
        self.plans[pid] = plan
        return dict(plan)

    def get_plan_step(self, plan_id: UUID, step_id: UUID) -> dict[str, Any] | None:
        plan = self.plans.get(str(plan_id))
        if plan is None:
            return None
        for step in plan["steps"]:
            if step["id"] == str(step_id):
                return dict(step)
        return None

    def update_plan_step_decision(
        self,
        *,
        plan_id: UUID,
        step_id: UUID,
        status: str,
        officer_decision: str,
        decided_by: UUID,
    ) -> dict[str, Any]:
        plan = self.plans[str(plan_id)]
        for step in plan["steps"]:
            if step["id"] == str(step_id):
                step["status"] = status
                step["officer_decision"] = officer_decision
                step["decided_by"] = str(decided_by)
                step["decided_at"] = utc_now().isoformat()
                return dict(step)
        raise KeyError("Step not found")

    def save_generated_document(
        self,
        *,
        case_id: UUID,
        created_by: UUID,
        document_type: str,
        format: str,
        version: int,
        filename: str,
        storage_path: str,
        sha256: str,
        size_bytes: int,
        metadata_json: dict[str, Any],
    ) -> dict[str, Any]:
        did = str(uuid.uuid4())
        doc = {
            "id": did,
            "case_id": str(case_id),
            "created_by": str(created_by),
            "document_type": document_type,
            "format": format,
            "version": version,
            "filename": filename,
            "storage_path": storage_path,
            "sha256": sha256,
            "size_bytes": size_bytes,
            "metadata_json": dict(metadata_json),
            "created_at": utc_now().isoformat(),
        }
        self.documents[did] = doc
        return dict(doc)

    def list_generated_documents(self, case_id: UUID) -> list[dict[str, Any]]:
        docs = [d for d in self.documents.values() if d["case_id"] == str(case_id)]
        docs.sort(key=lambda d: d["created_at"], reverse=True)
        return [dict(d) for d in docs]

    def get_generated_document(self, document_id: UUID) -> dict[str, Any] | None:
        d = self.documents.get(str(document_id))
        return dict(d) if d is not None else None

    def audit(
        self,
        *,
        user_id: UUID | None,
        case_id: UUID | None,
        event_type: str,
        details: dict[str, Any],
        source_reference: str,
    ) -> None:
        self.audit_events.append(
            {
                "user_id": str(user_id) if user_id else None,
                "case_id": str(case_id) if case_id else None,
                "event_type": event_type,
                "details": details,
                "source_reference": source_reference,
                "occurred_at": utc_now().isoformat(),
            }
        )
