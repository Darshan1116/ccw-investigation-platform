"""Database/repository-backed evidence citation validation and grounding status."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from app.ai.repository import AIRepository
from app.ai.schemas import GroundingStatus, ValidatedCitation


def _norm_str(value: Any) -> str:
    return "" if value is None else str(value).strip()


def validate_citations(
    *,
    case_id: UUID,
    candidate_refs: list[dict[str, Any]],
    returned_refs: list[dict[str, Any]],
    repo: AIRepository,
) -> tuple[list[ValidatedCitation], int, GroundingStatus]:
    """Validate citations against BOTH persisted case records and tool-returned references.

    Returns `(validated_citations, rejected_count, grounding_status)`.
    Never accepts AI-fabricated citations or cross-case references.
    """
    case_id_str = str(case_id)
    case_info = repo.get_case_info(case_id)
    if case_info is None:
        return [], len(candidate_refs), "unsupported"

    # Build authoritative lookup maps strictly for this case
    evidence_files = {
        str(f.get("evidence_id") or f.get("id") or ""): f
        for f in repo.list_evidence_files(case_id)
    }
    norm_records = repo.list_normalized_records(case_id)
    records_by_id = {
        str(r.get("id") or r.get("record_id") or ""): r
        for r in norm_records
        if r.get("id") or r.get("record_id")
    }
    # Index returned refs from the tool call so citations must come from actual tool output
    returned_keys: set[tuple[str, str, int | None, int | None]] = set()
    for rref in returned_refs:
        fid = _norm_str(rref.get("evidence_file_id") or rref.get("evidence_record_id"))
        rid = _norm_str(rref.get("record_id"))
        row_no = rref.get("row_number") if rref.get("row_number") is not None else rref.get("source_row")
        page_no = rref.get("page_number") if rref.get("page_number") is not None else rref.get("source_page")
        returned_keys.add((fid, rid, row_no, page_no))

    validated: list[ValidatedCitation] = []
    seen_out: set[tuple[str, str, int | None, int | None]] = set()
    rejected = 0

    for ref in candidate_refs:
        ref_case_id = _norm_str(ref.get("case_id") or case_id_str)
        if ref_case_id != case_id_str:
            rejected += 1
            continue

        fid = _norm_str(ref.get("evidence_file_id") or ref.get("evidence_record_id"))
        rid = _norm_str(ref.get("record_id"))
        row_no = ref.get("row_number") if ref.get("row_number") is not None else ref.get("source_row")
        page_no = ref.get("page_number") if ref.get("page_number") is not None else ref.get("source_page")
        sheet = ref.get("sheet_name") if ref.get("sheet_name") is not None else ref.get("source_sheet")

        if not fid:
            rejected += 1
            continue

        # Must belong to the actual tool output returned in this request
        if (fid, rid, row_no, page_no) not in returned_keys:
            rejected += 1
            continue

        # If record_id is provided, it must exist in this case and match parent file & coordinates
        orig_filename = _norm_str(ref.get("original_filename") or ref.get("source_file"))
        sha = _norm_str(ref.get("source_sha256"))
        rtype = _norm_str(ref.get("record_type"))

        if rid:
            db_rec = records_by_id.get(rid)
            if db_rec is None:
                rejected += 1
                continue
            if _norm_str(db_rec.get("case_id")) != case_id_str:
                rejected += 1
                continue
            if _norm_str(db_rec.get("evidence_record_id")) != fid:
                rejected += 1
                continue
            if row_no is not None and db_rec.get("source_row") != row_no:
                rejected += 1
                continue
            if page_no is not None and db_rec.get("source_page") != page_no:
                rejected += 1
                continue
            orig_filename = orig_filename or _norm_str(db_rec.get("source_file"))
            sha = sha or _norm_str(db_rec.get("source_sha256"))
            rtype = rtype or _norm_str(db_rec.get("record_type"))
            sheet = sheet if sheet is not None else db_rec.get("source_sheet")
        else:
            # No record_id: parent evidence file must belong to this case
            if evidence_files and fid not in evidence_files:
                rejected += 1
                continue
            if not evidence_files:
                # Even without explicit file rows (e.g., synthetic test records), require matching normalized record file_id
                if not any(_norm_str(r.get("evidence_record_id")) == fid for r in norm_records):
                    rejected += 1
                    continue

        dedup_key = (fid, rid, row_no, page_no)
        if dedup_key in seen_out:
            continue
        seen_out.add(dedup_key)

        validated.append(
            ValidatedCitation(
                case_id=case_id_str,
                evidence_file_id=fid,
                record_id=rid or None,
                record_type=rtype,
                original_filename=orig_filename,
                sheet_name=sheet,
                row_number=row_no,
                page_number=page_no,
                source_sha256=sha,
            )
        )

    if not validated:
        status: GroundingStatus = "unsupported"
    elif rejected > 0:
        status = "partial"
    else:
        status = "verified"

    return validated, rejected, status
