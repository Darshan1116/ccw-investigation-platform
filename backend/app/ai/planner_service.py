"""Case summarization, investigation planner, and dynamic versioned plan revision (Milestone 3)."""

from __future__ import annotations

import hashlib
import json
from typing import Any
from uuid import UUID

from app.ai.citations import validate_citations
from app.ai.repository import AIRepository
from app.ai.schemas import (
    CaseSummaryResponse,
    GroundingStatus,
    InvestigationPlanOut,
    PlanStepDecisionRequest,
    PlanStepOut,
    SummarySectionItem,
    ValidatedCitation,
)
from app.ai.tools import _collect_source_refs
from app.core.errors import ForbiddenError, NotFoundError
from app.evidence.analytics import (
    compute_call_bank_match,
    compute_cross_case_links,
    compute_top_contacts,
)


def compute_evidence_fingerprint(repo: AIRepository, case_id: UUID) -> str:
    """Compute a deterministic SHA-256 fingerprint of current case evidence state."""
    files = repo.list_evidence_files(case_id)
    records = repo.list_normalized_records(case_id)
    file_sig = sorted(
        (
            str(f.get("evidence_id") or f.get("id") or ""),
            str(f.get("file_hash_sha256") or ""),
            int(f.get("extracted_record_count") or 0),
        )
        for f in files
    )
    rec_sig = sorted(
        (
            str(r.get("id") or r.get("record_id") or ""),
            str(r.get("record_type") or ""),
            str(r.get("record_hash_sha256") or r.get("source_sha256") or ""),
        )
        for r in records
    )
    encoded = json.dumps(
        {"files": file_sig, "records_count": len(rec_sig), "records": rec_sig[:500]},
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _analyze_case_evidence(
    repo: AIRepository, case_id: UUID, actor: Any
) -> dict[str, Any]:
    """Run Member 2's deterministic analytics across available case evidence."""
    files = repo.list_evidence_files(case_id)
    all_records = repo.list_normalized_records(case_id)
    counts_by_type: dict[str, int] = {}
    for rec in all_records:
        rt = str(rec.get("record_type") or "unknown")
        counts_by_type[rt] = counts_by_type.get(rt, 0) + 1

    cdr_records = [r for r in all_records if r.get("record_type") == "cdr_record"]
    bank_records = [r for r in all_records if r.get("record_type") == "bank_transaction"]
    link_records = [
        r
        for r in all_records
        if r.get("record_type") in ("cdr_record", "ipdr_record", "bank_transaction", "caf_record")
    ]

    top_contacts = compute_top_contacts(case_id=str(case_id), records=cdr_records, limit=5)
    call_bank = compute_call_bank_match(
        case_id=str(case_id), records=cdr_records + bank_records, window_minutes=30, limit=15
    )

    siblings = repo.list_authorized_other_cases(actor, exclude_case_id=case_id)
    other_map = {
        str(sib_id): (
            crime_no,
            repo.list_normalized_records(
                sib_id,
                record_types=["cdr_record", "ipdr_record", "bank_transaction", "caf_record"],
            ),
        )
        for sib_id, crime_no in siblings
    }
    cross_links = compute_cross_case_links(
        source_case_id=str(case_id),
        source_records=link_records,
        authorized_other_cases=other_map,
    )

    all_refs: list[dict[str, Any]] = []
    _collect_source_refs(top_contacts, all_refs)
    _collect_source_refs(call_bank, all_refs)
    _collect_source_refs(cross_links, all_refs)

    return {
        "files": files,
        "all_records": all_records,
        "counts_by_type": counts_by_type,
        "top_contacts": top_contacts,
        "call_bank": call_bank,
        "cross_links": cross_links,
        "source_refs": all_refs,
    }


def _validate_subset(
    repo: AIRepository,
    case_id: UUID,
    subset_refs: list[dict[str, Any]],
    all_returned_refs: list[dict[str, Any]],
) -> list[ValidatedCitation]:
    if not subset_refs:
        return []
    candidates = [{**r, "case_id": str(case_id)} for r in subset_refs[:20]]
    validated, _, _ = validate_citations(
        case_id=case_id,
        candidate_refs=candidates,
        returned_refs=all_returned_refs,
        repo=repo,
    )
    return validated


def generate_case_summary(
    *, case_id: UUID, actor: Any, repo: AIRepository
) -> CaseSummaryResponse:
    """Create and persist a structured, evidence-grounded case summary."""
    case_info = repo.get_case_info(case_id)
    if case_info is None:
        raise NotFoundError(code="CASE_NOT_FOUND", message="Case not found.")

    analysis = _analyze_case_evidence(repo, case_id, actor)
    fingerprint = compute_evidence_fingerprint(repo, case_id)
    counts = analysis["counts_by_type"]
    files = analysis["files"]
    all_refs = analysis["source_refs"]

    verified_facts: list[SummarySectionItem] = []
    important_evidence: list[dict[str, Any]] = []
    identified_patterns: list[SummarySectionItem] = []
    possible_leads: list[SummarySectionItem] = []
    missing_information: list[str] = []
    unverified_assumptions: list[str] = []
    collected_cites: list[ValidatedCitation] = []

    verified_facts.append(
        SummarySectionItem(
            statement=(
                f"Case {case_info['crime_number']} ({case_info['district']}, "
                f"{case_info['police_station']}) has status '{case_info['status']}' with "
                f"{len(files)} ingested evidence file(s) and {len(analysis['all_records'])} normalized record(s)."
            ),
            citations=[],
        )
    )

    for f in files[:15]:
        important_evidence.append(
            {
                "evidence_file_id": f.get("evidence_id") or f.get("id"),
                "filename": f.get("original_filename"),
                "category": f.get("evidence_category"),
                "processing_status": f.get("processing_status"),
                "extracted_record_count": f.get("extracted_record_count", 0),
                "sha256": f.get("file_hash_sha256"),
            }
        )

    top_c = analysis["top_contacts"].get("contacts") or []
    if top_c:
        lead_c = top_c[0]
        cites = _validate_subset(
            repo, case_id, lead_c.get("sample_source_refs") or [], all_refs
        )
        collected_cites.extend(cites)
        identified_patterns.append(
            SummarySectionItem(
                statement=(
                    f"Most frequently contacted number in analyzed CDR records is "
                    f"{lead_c['contact_number']} ({lead_c['call_count']} calls, "
                    f"{lead_c['total_duration_seconds']}s total duration)."
                ),
                citations=cites,
            )
        )

    cb_matches = analysis["call_bank"].get("matches") or []
    if cb_matches:
        sample_refs: list[dict[str, Any]] = []
        for m in cb_matches[:5]:
            if m.get("call_source_ref"):
                sample_refs.append(m["call_source_ref"])
            if m.get("bank_source_ref"):
                sample_refs.append(m["bank_source_ref"])
        cites = _validate_subset(repo, case_id, sample_refs, all_refs)
        collected_cites.extend(cites)
        possible_leads.append(
            SummarySectionItem(
                statement=(
                    f"{analysis['call_bank']['total_matches']} temporal correlation(s) detected "
                    f"between CDR calls and bank transactions within 30 minutes. "
                    "Proximity in time indicates an investigative lead only, not causation."
                ),
                citations=cites,
            )
        )

    xlinks = analysis["cross_links"].get("links") or []
    if xlinks:
        sample_x_refs: list[dict[str, Any]] = []
        for lk in xlinks[:5]:
            sample_x_refs.extend(lk.get("source_refs") or [])
        cites = _validate_subset(repo, case_id, sample_x_refs, all_refs)
        collected_cites.extend(cites)
        possible_leads.append(
            SummarySectionItem(
                statement=(
                    f"{analysis['cross_links']['total_links']} shared identifier(s) found across "
                    "authorized cases. Officer validation is required before linking cases."
                ),
                citations=cites,
            )
        )

    # Identify missing evidence categories honestly
    expected_categories = {
        "cdr_record": "CDR (Call Detail Records)",
        "caf_record": "CAF (Customer Application Form / subscriber KYC)",
        "bank_transaction": "Bank transaction statements",
        "ipdr_record": "IPDR (IP Detail Records)",
        "whatsapp_message": "WhatsApp chat export",
    }
    for rtype, label in expected_categories.items():
        if counts.get(rtype, 0) == 0:
            missing_information.append(f"No {label} imported for this case yet.")

    unverified_assumptions.extend(
        [
            "Phone number ownership cannot be confirmed without verified CAF/KYC records.",
            "Temporal proximity between calls and bank transactions does not prove coordination or intent.",
            "Shared identifiers across cases require manual officer verification before assuming linkage.",
        ]
    )

    if collected_cites and len(missing_information) == 0:
        grounding_status: GroundingStatus = "verified"
    elif collected_cites or files:
        grounding_status = "partial"
    else:
        grounding_status = "unsupported"

    # Deduplicate citations by (file_id, record_id, row, page)
    seen: set[tuple[str, str | None, int | None, int | None]] = set()
    unique_cites: list[ValidatedCitation] = []
    for c in collected_cites:
        k = (c.evidence_file_id, c.record_id, c.row_number, c.page_number)
        if k not in seen:
            seen.add(k)
            unique_cites.append(c)

    summary_json = {
        "verified_facts": [item.model_dump() for item in verified_facts],
        "important_evidence": important_evidence,
        "identified_patterns": [item.model_dump() for item in identified_patterns],
        "possible_leads": [item.model_dump() for item in possible_leads],
        "missing_information": missing_information,
        "unverified_assumptions": unverified_assumptions,
    }
    saved = repo.save_summary(
        case_id=case_id,
        created_by=actor.id,
        summary_json=summary_json,
        citations=[c.model_dump() for c in unique_cites],
        grounding_status=grounding_status,
        evidence_fingerprint=fingerprint,
    )
    repo.audit(
        user_id=actor.id,
        case_id=case_id,
        event_type="AI_CASE_SUMMARY_GENERATED",
        details={
            "summary_id": saved["summary_id"],
            "grounding_status": grounding_status,
            "citation_count": len(unique_cites),
            "evidence_fingerprint": fingerprint,
        },
        source_reference=f"POST /api/ai/cases/{case_id}/summary",
    )
    return CaseSummaryResponse(**saved)


def _build_candidate_steps(
    repo: AIRepository, case_id: UUID, analysis: dict[str, Any]
) -> list[dict[str, Any]]:
    """Generate evidence-backed candidate investigation steps (all initially 'Proposed')."""
    steps: list[dict[str, Any]] = []
    counts = analysis["counts_by_type"]
    all_refs = analysis["source_refs"]

    top_c = analysis["top_contacts"].get("contacts") or []
    if top_c:
        lead = top_c[0]
        cites = _validate_subset(
            repo, case_id, lead.get("sample_source_refs") or [], all_refs
        )
        steps.append(
            {
                "title": f"Review frequent contact {lead['contact_number']}",
                "description": (
                    f"Inspect call history and verify subscriber identity (CAF/KYC) for "
                    f"{lead['contact_number']} ({lead['call_count']} calls, {lead['total_duration_seconds']}s)."
                ),
                "rationale": "Highest call frequency identified by deterministic CDR analytics.",
                "priority": "High",
                "prerequisites": ["Verify officer approval before issuing subscriber requisition."],
                "citations": [c.model_dump() for c in cites],
                "status": "Proposed",
            }
        )

    cb_matches = analysis["call_bank"].get("matches") or []
    if cb_matches:
        refs: list[dict[str, Any]] = []
        for m in cb_matches[:4]:
            if m.get("call_source_ref"):
                refs.append(m["call_source_ref"])
            if m.get("bank_source_ref"):
                refs.append(m["bank_source_ref"])
        cites = _validate_subset(repo, case_id, refs, all_refs)
        steps.append(
            {
                "title": "Verify call-to-bank temporal correlations",
                "description": (
                    f"Examine the {analysis['call_bank']['total_matches']} call/transaction pair(s) "
                    "occurring within 30 minutes and confirm beneficiary account details / UTRs."
                ),
                "rationale": "Temporal proximity warrants manual verification (not proof of causation).",
                "priority": "High",
                "prerequisites": ["Authenticated bank statement and CDR records."],
                "citations": [c.model_dump() for c in cites],
                "status": "Proposed",
            }
        )

    xlinks = analysis["cross_links"].get("links") or []
    if xlinks:
        refs = []
        for lk in xlinks[:4]:
            refs.extend(lk.get("source_refs") or [])
        cites = _validate_subset(repo, case_id, refs, all_refs)
        steps.append(
            {
                "title": "Validate shared identifiers across authorized cases",
                "description": (
                    f"Review {analysis['cross_links']['total_links']} shared indicator(s) "
                    "across authorized cases with the supervisory officer."
                ),
                "rationale": "Shared identifiers indicate potential investigative leads requiring manual review.",
                "priority": "Medium",
                "prerequisites": ["Supervisory review of authorized cross-case records."],
                "citations": [c.model_dump() for c in cites],
                "status": "Proposed",
            }
        )

    if counts.get("caf_record", 0) == 0 and counts.get("cdr_record", 0) > 0:
        steps.append(
            {
                "title": "Obtain CAF/KYC records for key phone numbers",
                "description": "Request subscriber registration details (CAF/KYC) for numbers observed in CDR logs.",
                "rationale": "No CAF records are currently imported; ownership cannot be verified from CDR alone.",
                "priority": "Medium",
                "prerequisites": ["Authorized legal requisition per department SOP."],
                "citations": [],
                "status": "Proposed",
            }
        )

    if counts.get("bank_transaction", 0) == 0:
        steps.append(
            {
                "title": "Collect bank transaction statements if financial trail applies",
                "description": "Import verified bank statements via the evidence ingestion workflow to enable call-bank correlation.",
                "rationale": "No bank transaction records are currently available in this case.",
                "priority": "Low",
                "prerequisites": ["Confirm complaint involves financial loss or UPI/bank transfers."],
                "citations": [],
                "status": "Proposed",
            }
        )

    if not steps:
        steps.append(
            {
                "title": "Import primary case evidence records",
                "description": "Scan and confirm import of available evidence files (CDR, bank statements, IPDR, CAF, chats).",
                "rationale": "No normalized evidence records are currently present for automated analysis.",
                "priority": "High",
                "prerequisites": ["Case folder assigned inside EVIDENCE_ROOTS."],
                "citations": [],
                "status": "Proposed",
            }
        )

    return steps


def create_initial_plan(
    *, case_id: UUID, actor: Any, trigger_reason: str, repo: AIRepository
) -> InvestigationPlanOut:
    """Create a new investigation plan version (or Version 1 if none exists)."""
    analysis = _analyze_case_evidence(repo, case_id, actor)
    fingerprint = compute_evidence_fingerprint(repo, case_id)
    prev = repo.get_active_plan(case_id)
    steps = _build_candidate_steps(repo, case_id, analysis)

    changes = [
        {
            "change_type": "initial" if prev is None else "reassessed",
            "reason": trigger_reason,
            "details": {
                "evidence_file_count": len(analysis["files"]),
                "record_counts": analysis["counts_by_type"],
            },
        }
    ]
    plan = repo.create_plan_version(
        case_id=case_id,
        created_by=actor.id,
        trigger_reason=trigger_reason,
        evidence_fingerprint=fingerprint,
        summary=(
            f"Generated {len(steps)} proposed investigative step(s) from "
            f"{len(analysis['files'])} evidence file(s). Awaiting officer review."
        ),
        steps=steps,
        changes=changes,
        previous_plan_id=UUID(prev["id"]) if prev is not None else None,
    )
    repo.audit(
        user_id=actor.id,
        case_id=case_id,
        event_type="AI_PLAN_CREATED",
        details={"plan_id": plan["id"], "version": plan["version"], "step_count": len(steps)},
        source_reference=f"POST /api/ai/cases/{case_id}/plans",
    )
    return InvestigationPlanOut(**plan)


def revise_plan_for_new_evidence(
    *, case_id: UUID, actor: Any, trigger_reason: str, repo: AIRepository
) -> InvestigationPlanOut:
    """Compare current evidence against the active plan and create Version N+1.

    Preserves earlier versions and NEVER auto-rejects or auto-completes officer-approved steps.
    """
    prev = repo.get_active_plan(case_id)
    if prev is None:
        return create_initial_plan(
            case_id=case_id, actor=actor, trigger_reason=trigger_reason, repo=repo
        )

    analysis = _analyze_case_evidence(repo, case_id, actor)
    new_fingerprint = compute_evidence_fingerprint(repo, case_id)
    evidence_changed = new_fingerprint != prev["evidence_fingerprint"]

    candidate_steps = _build_candidate_steps(repo, case_id, analysis)
    prev_by_title = {s["title"]: s for s in prev["steps"]}
    merged_steps: list[dict[str, Any]] = []
    changes: list[dict[str, Any]] = []
    seen_titles: set[str] = set()

    # Preserve officer-approved/completed/rejected steps untouched
    for old_step in prev["steps"]:
        if old_step["status"] in ("Approved", "Completed", "Rejected"):
            preserved = dict(old_step)
            preserved.pop("id", None)
            preserved.pop("plan_id", None)
            merged_steps.append(preserved)
            seen_titles.add(old_step["title"])
            changes.append(
                {
                    "change_type": "preserved_approval",
                    "reason": (
                        f"Preserved officer decision ({old_step['status']}) for step "
                        f"'{old_step['title']}'."
                    ),
                    "details": {"previous_status": old_step["status"]},
                }
            )

    for cand in candidate_steps:
        title = cand["title"]
        if title in seen_titles:
            continue
        if title in prev_by_title:
            old_cites_count = len(prev_by_title[title].get("citations") or [])
            new_cites_count = len(cand.get("citations") or [])
            if new_cites_count != old_cites_count:
                changes.append(
                    {
                        "change_type": "updated",
                        "reason": f"Updated citations for step '{title}' based on current evidence.",
                        "details": {"old_citations": old_cites_count, "new_citations": new_cites_count},
                    }
                )
            else:
                changes.append(
                    {
                        "change_type": "reassessed",
                        "reason": f"Reassessed step '{title}' against updated evidence state.",
                        "details": {},
                    }
                )
        else:
            changes.append(
                {
                    "change_type": "added",
                    "reason": f"Added new evidence-backed step '{title}'.",
                    "details": {"priority": cand["priority"]},
                }
            )
        merged_steps.append(cand)
        seen_titles.add(title)

    changes.insert(
        0,
        {
            "change_type": "superseded",
            "reason": (
                f"Version {prev['version']} superseded due to: {trigger_reason} "
                f"(evidence_changed={evidence_changed})."
            ),
            "details": {
                "previous_version": prev["version"],
                "evidence_changed": evidence_changed,
                "previous_fingerprint": prev["evidence_fingerprint"],
                "new_fingerprint": new_fingerprint,
            },
        },
    )

    revised = repo.create_plan_version(
        case_id=case_id,
        created_by=actor.id,
        trigger_reason=trigger_reason,
        evidence_fingerprint=new_fingerprint,
        summary=(
            f"Revised from Version {prev['version']} to Version {prev['version'] + 1} "
            f"(evidence_changed={evidence_changed}). Preserved all officer decisions."
        ),
        steps=merged_steps,
        changes=changes,
        previous_plan_id=UUID(prev["id"]),
    )
    repo.audit(
        user_id=actor.id,
        case_id=case_id,
        event_type="AI_PLAN_REVISED",
        details={
            "previous_plan_id": prev["id"],
            "new_plan_id": revised["id"],
            "version": revised["version"],
            "evidence_changed": evidence_changed,
        },
        source_reference=f"POST /api/ai/cases/{case_id}/plans/revise",
    )
    return InvestigationPlanOut(**revised)


def record_step_decision(
    *,
    plan_id: UUID,
    step_id: UUID,
    actor: Any,
    decision: PlanStepDecisionRequest,
    repo: AIRepository,
) -> PlanStepOut:
    """Record an officer's explicit approval, rejection, or completion of a step."""
    plan = repo.get_plan(plan_id)
    if plan is None:
        raise NotFoundError(code="PLAN_NOT_FOUND", message="Investigation plan not found.")
    step = repo.get_plan_step(plan_id, step_id)
    if step is None:
        raise NotFoundError(code="STEP_NOT_FOUND", message="Plan step not found.")
    if step["case_id"] != plan["case_id"]:
        raise ForbiddenError("Step does not belong to the requested plan's case.")

    updated = repo.update_plan_step_decision(
        plan_id=plan_id,
        step_id=step_id,
        status=decision.status,
        officer_decision=decision.officer_decision.strip(),
        decided_by=actor.id,
    )
    repo.audit(
        user_id=actor.id,
        case_id=UUID(plan["case_id"]),
        event_type="AI_PLAN_STEP_DECIDED",
        details={
            "plan_id": str(plan_id),
            "step_id": str(step_id),
            "status": decision.status,
            "officer_decision": decision.officer_decision.strip(),
        },
        source_reference=f"POST /api/ai/plans/{plan_id}/steps/{step_id}/decision",
    )
    return PlanStepOut(**updated)
