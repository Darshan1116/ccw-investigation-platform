"""Central ORM model imports so Alembic autogenerate discovers all tables."""

from app.ai.models import (
    ChatMessage,
    ChatSession,
    ChatSummary,
    GeneratedDocument,
    InvestigationPlan,
    ModelSession,
    PlanChange,
    PlanStep,
)
from app.audit.models import AuditEvent
from app.auth.models import UserSession
from app.cases.models import Case, CaseAccess, CaseFolder
from app.core.db import Base
from app.evidence.models import (
    EvidenceImportJob,
    EvidenceInventoryItem,
    EvidenceNormalizedRecord,
    EvidenceRecord,
    EvidenceRejectedRow,
)
from app.settings.models import SystemSetting
from app.users.models import User

__all__ = [
    "Base",
    "User",
    "UserSession",
    "Case",
    "CaseFolder",
    "CaseAccess",
    "AuditEvent",
    "SystemSetting",
    "EvidenceImportJob",
    "EvidenceRecord",
    "EvidenceInventoryItem",
    "EvidenceNormalizedRecord",
    "EvidenceRejectedRow",
    "ModelSession",
    "ChatSession",
    "ChatMessage",
    "ChatSummary",
    "InvestigationPlan",
    "PlanStep",
    "PlanChange",
    "GeneratedDocument",
]
