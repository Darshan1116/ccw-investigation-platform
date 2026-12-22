"""PDF (ReportLab) and DOCX (python-docx) investigation report generator (Milestone 3)."""

from __future__ import annotations

import hashlib
import io
from pathlib import Path
from typing import Any
from uuid import UUID

from docx import Document
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

from app.ai.planner_service import create_initial_plan, generate_case_summary
from app.ai.repository import AIRepository
from app.ai.schemas import DocumentFormat, DocumentType, GeneratedDocumentOut
from app.core.config import get_settings
from app.core.errors import NotFoundError
from app.core.security import utc_now

_DISCLAIMER = (
    "DISCLAIMER: This document is generated for law-enforcement investigation support only. "
    "Verified facts are separated from investigative leads and correlations. "
    "Correlations and AI recommendations do not constitute proof of guilt or authorize legal action."
)


def _gather_report_sections(
    *, case_id: UUID, actor: Any, document_type: DocumentType, repo: AIRepository
) -> tuple[dict[str, Any], list[tuple[str, list[str]]], list[dict[str, Any]], int]:
    case_info = repo.get_case_info(case_id)
    if case_info is None:
        raise NotFoundError(code="CASE_NOT_FOUND", message="Case not found.")

    sections: list[tuple[str, list[str]]] = []
    citations: list[dict[str, Any]] = []
    version = 1

    if document_type in ("case_summary", "evidence_analysis", "progress_report"):
        summaries = repo.list_summaries(case_id)
        summary = summaries[0] if summaries else generate_case_summary(
            case_id=case_id, actor=actor, repo=repo
        ).model_dump()
        citations.extend(summary.get("citations") or [])
        sections.append(
            (
                "1. Verified Facts",
                [item["statement"] for item in (summary.get("verified_facts") or [])]
                or ["No verified facts recorded yet."],
            )
        )
        sections.append(
            (
                "2. Important Evidence",
                [
                    f"{ev.get('filename')} ({ev.get('category')}, status={ev.get('processing_status')}, "
                    f"records={ev.get('extracted_record_count', 0)}, sha256={ev.get('sha256')})"
                    for ev in (summary.get("important_evidence") or [])
                ]
                or ["No ingested evidence files recorded yet."],
            )
        )
        sections.append(
            (
                "3. Identified Patterns",
                [item["statement"] for item in (summary.get("identified_patterns") or [])]
                or ["No patterns identified from current records."],
            )
        )
        sections.append(
            (
                "4. Possible Investigative Leads (Not Proof)",
                [item["statement"] for item in (summary.get("possible_leads") or [])]
                or ["No investigative leads identified yet."],
            )
        )
        sections.append(
            (
                "5. Missing Information & Unverified Assumptions",
                list(summary.get("missing_information") or [])
                + list(summary.get("unverified_assumptions") or []),
            )
        )

    if document_type in ("investigation_plan", "progress_report"):
        plan = repo.get_active_plan(case_id)
        if plan is None:
            plan = create_initial_plan(
                case_id=case_id,
                actor=actor,
                trigger_reason="Generated automatically for report export.",
                repo=repo,
            ).model_dump()
        version = int(plan.get("version", 1))
        step_lines: list[str] = []
        for s in plan.get("steps") or []:
            step_lines.append(
                f"[v{version} | {s['priority']} | {s['status']}] {s['title']} — {s['description']} "
                f"(Rationale: {s['rationale']})"
            )
            citations.extend(s.get("citations") or [])
        sections.append(
            (
                f"Investigation Plan (Version {version})",
                [plan.get("summary", "")] + step_lines,
            )
        )

    return case_info, sections, citations, version


def _render_pdf(
    *,
    title: str,
    case_info: dict[str, Any],
    generated_by: str,
    version: int,
    sections: list[tuple[str, list[str]]],
    citations: list[dict[str, Any]],
) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, title=title)
    styles = getSampleStyleSheet()
    story = [
        Paragraph(title, styles["Title"]),
        Spacer(1, 8),
        Paragraph(
            f"<b>Case Reference:</b> {case_info['crime_number']} | "
            f"<b>Station:</b> {case_info['police_station']} | "
            f"<b>District:</b> {case_info['district']}",
            styles["Normal"],
        ),
        Paragraph(
            f"<b>Version:</b> {version} | "
            f"<b>Generated By:</b> {generated_by} | "
            f"<b>Generated At (UTC):</b> {utc_now().isoformat()}",
            styles["Normal"],
        ),
        Spacer(1, 10),
        Paragraph(f"<i>{_DISCLAIMER}</i>", styles["Normal"]),
        Spacer(1, 12),
    ]

    for heading, lines in sections:
        story.append(Paragraph(heading, styles["Heading2"]))
        for ln in lines:
            safe_ln = str(ln).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            story.append(Paragraph(f"• {safe_ln}", styles["Normal"]))
        story.append(Spacer(1, 8))

    story.append(Paragraph("Evidence Citations", styles["Heading2"]))
    if citations:
        for c in citations[:50]:
            line = (
                f"file={c.get('original_filename') or c.get('evidence_file_id')}, "
                f"record_id={c.get('record_id') or 'N/A'}, "
                f"row={c.get('row_number') or 'N/A'}, "
                f"page={c.get('page_number') or 'N/A'}"
            )
            safe_line = line.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            story.append(Paragraph(f"• {safe_line}", styles["Normal"]))
    else:
        story.append(Paragraph("No record-level citations available for current evidence.", styles["Normal"]))

    doc.build(story)
    return buf.getvalue()


def _render_docx(
    *,
    title: str,
    case_info: dict[str, Any],
    generated_by: str,
    version: int,
    sections: list[tuple[str, list[str]]],
    citations: list[dict[str, Any]],
) -> bytes:
    doc = Document()
    doc.add_heading(title, level=0)
    doc.add_paragraph(
        f"Case Reference: {case_info['crime_number']} | "
        f"Station: {case_info['police_station']} | District: {case_info['district']}"
    )
    doc.add_paragraph(
        f"Version: {version} | Generated By: {generated_by} | "
        f"Generated At (UTC): {utc_now().isoformat()}"
    )
    doc.add_paragraph(_DISCLAIMER)

    for heading, lines in sections:
        doc.add_heading(heading, level=1)
        for ln in lines:
            doc.add_paragraph(str(ln), style="List Bullet")

    doc.add_heading("Evidence Citations", level=1)
    if citations:
        for c in citations[:50]:
            doc.add_paragraph(
                f"file={c.get('original_filename') or c.get('evidence_file_id')}, "
                f"record_id={c.get('record_id') or 'N/A'}, "
                f"row={c.get('row_number') or 'N/A'}, "
                f"page={c.get('page_number') or 'N/A'}",
                style="List Bullet",
            )
    else:
        doc.add_paragraph("No record-level citations available for current evidence.")

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def generate_case_document(
    *,
    case_id: UUID,
    actor: Any,
    document_type: DocumentType,
    doc_format: DocumentFormat,
    repo: AIRepository,
    base_dir: Path | None = None,
) -> GeneratedDocumentOut:
    """Generate a PDF or DOCX report, store safely inside AI_DOCUMENTS_DIR, and log metadata."""
    case_info, sections, citations, version = _gather_report_sections(
        case_id=case_id, actor=actor, document_type=document_type, repo=repo
    )
    title_map = {
        "case_summary": "Case Summary Report",
        "evidence_analysis": "Evidence Analysis Summary",
        "investigation_plan": "Investigation Plan Report",
        "progress_report": "Investigation Progress Report",
    }
    title = f"{title_map[document_type]} — {case_info['crime_number']}"
    generated_by = getattr(actor, "username", str(actor.id))

    if doc_format == "pdf":
        data = _render_pdf(
            title=title,
            case_info=case_info,
            generated_by=generated_by,
            version=version,
            sections=sections,
            citations=citations,
        )
    else:
        data = _render_docx(
            title=title,
            case_info=case_info,
            generated_by=generated_by,
            version=version,
            sections=sections,
            citations=citations,
        )

    sha256_hex = hashlib.sha256(data).hexdigest()
    root_dir = (base_dir or Path(get_settings().ai_documents_dir)).resolve(strict=False)
    case_dir = (root_dir / str(case_id)).resolve(strict=False)
    if not case_dir.is_relative_to(root_dir):
        raise ValueError("Resolved document storage path escapes AI_DOCUMENTS_DIR.")
    case_dir.mkdir(parents=True, exist_ok=True)

    safe_crime = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in case_info["crime_number"])
    filename = f"{safe_crime}_{document_type}_v{version}.{doc_format}"
    target = (case_dir / filename).resolve(strict=False)
    if not target.is_relative_to(case_dir):
        raise ValueError("Target document filename escapes case document directory.")
    target.write_bytes(data)

    saved = repo.save_generated_document(
        case_id=case_id,
        created_by=actor.id,
        document_type=document_type,
        format=doc_format,
        version=version,
        filename=filename,
        storage_path=str(target),
        sha256=sha256_hex,
        size_bytes=len(data),
        metadata_json={"citation_count": len(citations), "crime_number": case_info["crime_number"]},
    )
    repo.audit(
        user_id=actor.id,
        case_id=case_id,
        event_type="AI_DOCUMENT_GENERATED",
        details={
            "document_id": saved["id"],
            "document_type": document_type,
            "format": doc_format,
            "version": version,
            "sha256": sha256_hex,
        },
        source_reference=f"POST /api/ai/cases/{case_id}/documents",
    )
    return GeneratedDocumentOut(**saved)
