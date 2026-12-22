"""Pydantic v2 schemas for Member 3 — AI Intelligence Module."""

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

GroundingStatus = Literal["verified", "partial", "unsupported"]
StepPriority = Literal["High", "Medium", "Low"]
StepStatus = Literal["Proposed", "Approved", "Rejected", "Completed"]
DocumentType = Literal[
    "case_summary", "evidence_analysis", "investigation_plan", "progress_report"
]
DocumentFormat = Literal["pdf", "docx"]


class ValidatedCitation(BaseModel):
    """Source-grounded evidence citation verified against backend records."""

    case_id: str
    evidence_file_id: str
    record_id: str | None = None
    record_type: str = ""
    original_filename: str = ""
    sheet_name: str | None = None
    row_number: int | None = None
    page_number: int | None = None
    source_sha256: str = ""


class ChatRequest(BaseModel):
    """Case-specific AI investigation chat request."""

    case_id: UUID
    message: str = Field(..., min_length=1, max_length=4000)
    session_id: UUID | None = None
    language: str = Field(default="en", min_length=2, max_length=20)


class ChatResponse(BaseModel):
    """Evidence-grounded AI chat response."""

    session_id: str
    message_id: str
    case_id: str
    answer: str
    language: str
    tool_used: str | None = None
    tool_args: dict[str, Any] | None = None
    citations: list[ValidatedCitation] = Field(default_factory=list)
    rejected_citations_count: int = 0
    grounding_status: GroundingStatus
    model_used: str
    llm_available: bool = True
    disclaimer: str = (
        "AI output is for investigation support only. It does not establish guilt "
        "or authorize police or legal actions."
    )


class ChatSessionOut(BaseModel):
    id: str
    case_id: str
    created_by: str
    title: str
    language: str
    created_at: str
    updated_at: str


class ChatMessageOut(BaseModel):
    id: str
    session_id: str
    case_id: str
    role: str
    content: str
    language: str
    tool_name: str | None = None
    tool_args: dict[str, Any] | None = None
    citations: list[dict[str, Any]] = Field(default_factory=list)
    grounding_status: str
    model_name: str | None = None
    created_at: str


class SummarySectionItem(BaseModel):
    statement: str
    citations: list[ValidatedCitation] = Field(default_factory=list)


class CaseSummaryResponse(BaseModel):
    summary_id: str
    case_id: str
    evidence_fingerprint: str
    grounding_status: GroundingStatus
    verified_facts: list[SummarySectionItem] = Field(default_factory=list)
    important_evidence: list[dict[str, Any]] = Field(default_factory=list)
    identified_patterns: list[SummarySectionItem] = Field(default_factory=list)
    possible_leads: list[SummarySectionItem] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    unverified_assumptions: list[str] = Field(default_factory=list)
    citations: list[ValidatedCitation] = Field(default_factory=list)
    created_at: str
    disclaimer: str = (
        "Investigative leads and correlations require officer verification and do not "
        "constitute proof or guilt attribution."
    )


class PlanCreateRequest(BaseModel):
    trigger_reason: str = Field(
        default="Officer requested initial investigation plan.",
        min_length=3,
        max_length=500,
    )


class PlanReviseRequest(BaseModel):
    trigger_reason: str = Field(
        default="New evidence imported; reassessing investigation plan.",
        min_length=3,
        max_length=500,
    )


class PlanStepDecisionRequest(BaseModel):
    status: Literal["Approved", "Rejected", "Completed"]
    officer_decision: str = Field(..., min_length=2, max_length=1000)


class PlanStepOut(BaseModel):
    id: str
    plan_id: str
    case_id: str
    step_order: int
    title: str
    description: str
    rationale: str
    priority: StepPriority
    prerequisites: list[str] = Field(default_factory=list)
    citations: list[ValidatedCitation] = Field(default_factory=list)
    status: StepStatus
    officer_decision: str | None = None
    decided_by: str | None = None
    decided_at: str | None = None


class PlanChangeOut(BaseModel):
    id: str
    plan_id: str
    previous_plan_id: str | None = None
    change_type: str
    reason: str
    details: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class InvestigationPlanOut(BaseModel):
    id: str
    case_id: str
    version: int
    parent_plan_id: str | None = None
    status: Literal["active", "superseded"]
    trigger_reason: str
    evidence_fingerprint: str
    summary: str
    created_by: str
    created_at: str
    steps: list[PlanStepOut] = Field(default_factory=list)
    changes: list[PlanChangeOut] = Field(default_factory=list)
    disclaimer: str = (
        "All recommended steps require officer review and approval. "
        "AI does not execute police or legal actions."
    )


class DocumentGenerateRequest(BaseModel):
    document_type: DocumentType
    format: DocumentFormat = "pdf"


class GeneratedDocumentOut(BaseModel):
    id: str
    case_id: str
    created_by: str
    document_type: DocumentType
    format: DocumentFormat
    version: int
    filename: str
    sha256: str
    size_bytes: int
    metadata_json: dict[str, Any] = Field(default_factory=dict)
    created_at: str
