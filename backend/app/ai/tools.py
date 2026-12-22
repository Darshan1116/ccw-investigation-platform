"""Allow-listed agentic AI tool registry wrapping Member 2 deterministic analytics.

Never executes arbitrary SQL, Python, shell commands, or filesystem access.
Every tool validates inputs with Pydantic and enforces strict case scoping.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re
from typing import Any, Callable, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.ai.repository import AIRepository
from app.core.errors import ValidationDomainError
from app.evidence.analytics import (
    compute_call_bank_match,
    compute_cross_case_links,
    compute_number_profile,
    compute_time_window,
    compute_top_contacts,
)

_PHONE_RE = re.compile(r"\+?\d[\d\s\-]{8,16}\d")
_HOUR_RANGE_RE = re.compile(
    r"(\d{1,2})\s*(am|pm)\s*(?:to|and|-|–)\s*(\d{1,2})\s*(am|pm)",
    re.IGNORECASE,
)
_TOP_N_RE = re.compile(r"\btop\s+(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)\b", re.IGNORECASE)
_WORD_NUMS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}


# ==============================================================================
# Pydantic Tool Argument Schemas (Allow-Listed)
# ==============================================================================


class TopContactsArgs(BaseModel):
    case_id: UUID
    phone_number: str | None = Field(default=None, min_length=3, max_length=64)
    limit: int = Field(default=5, ge=1, le=50)
    rank_by: Literal["call_count", "total_duration_seconds"] = "call_count"


class NumberProfileArgs(BaseModel):
    case_id: UUID
    phone_number: str = Field(..., min_length=3, max_length=64)
    include_samples: int = Field(default=10, ge=0, le=50)


class TimeWindowArgs(BaseModel):
    case_id: UUID
    start_time: datetime
    end_time: datetime
    record_types: list[str] | None = None
    phone_number: str | None = None
    limit: int = Field(default=50, ge=1, le=200)


class CallBankMatchArgs(BaseModel):
    case_id: UUID
    window_minutes: int = Field(default=30, ge=1, le=1440)
    direction: Literal["call_before_txn", "call_after_txn", "both"] = "both"
    phone_number: str | None = None
    min_amount: float | None = Field(default=None, ge=0)
    limit: int = Field(default=25, ge=1, le=100)


class CommonIdentifiersArgs(BaseModel):
    case_id: UUID


class RetrieveRecordsArgs(BaseModel):
    case_id: UUID
    record_type: str | None = None
    limit: int = Field(default=25, ge=1, le=100)
    offset: int = Field(default=0, ge=0)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    handler: Callable[[AIRepository, Any, BaseModel], dict[str, Any]]


@dataclass
class ToolExecutionResult:
    tool_name: str
    validated_args: dict[str, Any]
    result: dict[str, Any]
    source_refs: list[dict[str, Any]]


def _collect_source_refs(obj: Any, out: list[dict[str, Any]]) -> None:
    """Recursively harvest Member 2 `SourceRef` dicts from tool outputs."""
    if isinstance(obj, dict):
        if "source_file" in obj and ("evidence_record_id" in obj or "evidence_file_id" in obj):
            out.append(obj)
            return
        for val in obj.values():
            _collect_source_refs(val, out)
    elif isinstance(obj, list):
        for item in obj:
            _collect_source_refs(item, out)


def _exec_top_contacts(repo: AIRepository, _actor: Any, args: BaseModel) -> dict[str, Any]:
    a = TopContactsArgs.model_validate(args.model_dump())
    records = repo.list_normalized_records(a.case_id, record_types=["cdr_record"])
    return compute_top_contacts(
        case_id=str(a.case_id),
        records=records,
        phone_number=a.phone_number,
        limit=a.limit,
        rank_by=a.rank_by,
    )


def _exec_number_profile(repo: AIRepository, _actor: Any, args: BaseModel) -> dict[str, Any]:
    a = NumberProfileArgs.model_validate(args.model_dump())
    records = repo.list_normalized_records(
        a.case_id, record_types=["cdr_record", "caf_record", "whatsapp_message"]
    )
    return compute_number_profile(
        case_id=str(a.case_id),
        phone_number=a.phone_number,
        records=records,
        include_samples=a.include_samples,
    )


def _exec_time_window(repo: AIRepository, _actor: Any, args: BaseModel) -> dict[str, Any]:
    a = TimeWindowArgs.model_validate(args.model_dump())
    records = repo.list_normalized_records(a.case_id, record_types=a.record_types)
    start = a.start_time.replace(tzinfo=timezone.utc) if a.start_time.tzinfo is None else a.start_time.astimezone(timezone.utc)
    end = a.end_time.replace(tzinfo=timezone.utc) if a.end_time.tzinfo is None else a.end_time.astimezone(timezone.utc)
    return compute_time_window(
        case_id=str(a.case_id),
        records=records,
        start_time=start,
        end_time=end,
        record_types=a.record_types,
        phone_number=a.phone_number,
        limit=a.limit,
    )


def _exec_call_bank_match(repo: AIRepository, _actor: Any, args: BaseModel) -> dict[str, Any]:
    a = CallBankMatchArgs.model_validate(args.model_dump())
    records = repo.list_normalized_records(
        a.case_id, record_types=["cdr_record", "bank_transaction"]
    )
    return compute_call_bank_match(
        case_id=str(a.case_id),
        records=records,
        window_minutes=a.window_minutes,
        direction=a.direction,
        phone_number=a.phone_number,
        min_amount=a.min_amount,
        limit=a.limit,
    )


def _exec_common_identifiers(repo: AIRepository, actor: Any, args: BaseModel) -> dict[str, Any]:
    a = CommonIdentifiersArgs.model_validate(args.model_dump())
    link_types = ["cdr_record", "ipdr_record", "bank_transaction", "caf_record"]
    src_records = repo.list_normalized_records(a.case_id, record_types=link_types)
    siblings = repo.list_authorized_other_cases(actor, exclude_case_id=a.case_id)
    other_map = {
        str(sib_id): (crime_no, repo.list_normalized_records(sib_id, record_types=link_types))
        for sib_id, crime_no in siblings
    }
    return compute_cross_case_links(
        source_case_id=str(a.case_id),
        source_records=src_records,
        authorized_other_cases=other_map,
    )


def _exec_retrieve_records(repo: AIRepository, _actor: Any, args: BaseModel) -> dict[str, Any]:
    a = RetrieveRecordsArgs.model_validate(args.model_dump())
    items, total = repo.query_normalized_records(
        a.case_id,
        record_type=a.record_type,
        limit=a.limit,
        offset=a.offset,
    )
    # Attach explicit `source_ref` entries so citation validator harvests them uniformly
    for item in items:
        item["source_ref"] = {
            "record_id": item.get("record_id"),
            "evidence_record_id": item.get("evidence_record_id") or item.get("evidence_file_id"),
            "evidence_file_id": item.get("evidence_file_id") or item.get("evidence_record_id"),
            "record_type": item.get("record_type", ""),
            "source_file": item.get("source_file", ""),
            "source_sheet": item.get("source_sheet"),
            "source_page": item.get("source_page"),
            "source_row": item.get("source_row"),
            "row_number": item.get("source_row"),
            "source_sha256": item.get("source_sha256", ""),
        }
    return {
        "case_id": str(a.case_id),
        "total": total,
        "returned": len(items),
        "items": items,
    }


ALLOWED_TOOLS: dict[str, ToolSpec] = {
    "get_top_contacts": ToolSpec(
        name="get_top_contacts",
        description="Rank most frequent contacts by call count or duration.",
        args_model=TopContactsArgs,
        handler=_exec_top_contacts,
    ),
    "get_number_profile": ToolSpec(
        name="get_number_profile",
        description="Build activity profile for a specific phone number across CDR, CAF, and WhatsApp.",
        args_model=NumberProfileArgs,
        handler=_exec_number_profile,
    ),
    "get_calls_in_time_window": ToolSpec(
        name="get_calls_in_time_window",
        description="Retrieve chronological events within a UTC time window.",
        args_model=TimeWindowArgs,
        handler=_exec_time_window,
    ),
    "match_call_to_bank": ToolSpec(
        name="match_call_to_bank",
        description="Temporally correlate phone calls and bank transactions within a time window.",
        args_model=CallBankMatchArgs,
        handler=_exec_call_bank_match,
    ),
    "find_common_identifiers": ToolSpec(
        name="find_common_identifiers",
        description="Find shared identifiers across authorized cases only.",
        args_model=CommonIdentifiersArgs,
        handler=_exec_common_identifiers,
    ),
    "retrieve_evidence_records": ToolSpec(
        name="retrieve_evidence_records",
        description="Retrieve paginated normalized evidence records for the case.",
        args_model=RetrieveRecordsArgs,
        handler=_exec_retrieve_records,
    ),
}


def execute_tool(
    tool_name: str,
    raw_args: dict[str, Any],
    *,
    repo: AIRepository,
    actor: Any,
    authorized_case_id: UUID,
) -> ToolExecutionResult:
    """Validate and execute an allow-listed tool strictly scoped to `authorized_case_id`."""
    spec = ALLOWED_TOOLS.get(tool_name)
    if spec is None:
        raise ValidationDomainError(
            code="AI_TOOL_NOT_ALLOWED",
            message=f"Tool '{tool_name}' is not in the allow-listed registry.",
        )

    # Always force case_id to the already-authorized case to prevent prompt injection pivots.
    safe_args = {**raw_args, "case_id": authorized_case_id}
    validated = spec.args_model.model_validate(safe_args)
    result = spec.handler(repo, actor, validated)

    refs: list[dict[str, Any]] = []
    if tool_name == "find_common_identifiers":
        for link in result.get("links") or []:
            refs.extend(link.get("source_refs") or [])
    else:
        _collect_source_refs(result, refs)
    return ToolExecutionResult(
        tool_name=tool_name,
        validated_args=validated.model_dump(mode="json"),
        result=result,
        source_refs=refs,
    )


def _to_24h(hour: int, meridiem: str) -> int:
    h = hour % 12
    if meridiem.lower() == "pm":
        h += 12
    return h


def _has_keyword(text: str, *keywords: str) -> bool:
    """Match ASCII/Latin keywords on word boundaries; match non-ASCII script substrings directly."""
    for kw in keywords:
        if kw.isascii():
            if re.search(rf"\b{re.escape(kw)}", text):
                return True
        elif kw in text:
            return True
    return False


def select_tool_for_question(
    message: str,
    *,
    case_id: UUID,
    repo: AIRepository | None = None,
) -> tuple[str | None, dict[str, Any]]:
    """Deterministically route English, Tamil, and Tanglish questions to allow-listed tools."""
    low = message.strip().lower()

    # Cross-case common identifiers (English / Tamil / Tanglish)
    if _has_keyword(
        low,
        "common identifier",
        "cross-case",
        "cross case",
        "linked case",
        "shared number",
        "other case",
        "பொதுவான",
        "மற்ற வழக்கு",
        "vera case",
        "common number",
    ):
        return "find_common_identifiers", {"case_id": case_id}

    # Call-to-bank temporal correlation
    if _has_keyword(
        low,
        "bank",
        "transaction",
        "upi",
        "debit",
        "credit",
        "utr",
        "வங்கி",
        "பரிவர்த்தனை",
        "panam",
        "transfer",
    ) and _has_keyword(
        low,
        "call",
        "cdr",
        "relation",
        "match",
        "correlat",
        "அழைப்பு",
        "phone",
        "thodarbu",
    ):
        return "match_call_to_bank", {"case_id": case_id, "window_minutes": 30}

    # Top contacts (English / Tamil / Tanglish)
    if _has_keyword(
        low,
        "top contact",
        "top five",
        "top 5",
        "top 10",
        "most frequent",
        "frequent contact",
        "busiest contact",
        "முக்கிய தொடர்பு",
        "அதிக அழைப்பு",
        "adhigam call",
        "top",
    ) and _has_keyword(
        low,
        "contact",
        "call",
        "number",
        "தொடர்பு",
        "அழைப்பு",
        "kaatu",
        "sollu",
        "five",
        "5",
        "10",
        "3",
    ):
        m = _TOP_N_RE.search(low)
        limit = 5
        if m:
            tok = m.group(1).lower()
            limit = int(tok) if tok.isdigit() else _WORD_NUMS.get(tok, 5)
        rank_by = "total_duration_seconds" if "duration" in low or "longest" in low else "call_count"
        return "get_top_contacts", {"case_id": case_id, "limit": max(1, min(limit, 50)), "rank_by": rank_by}

    # Time window (e.g., "calls between 2 AM and 4 AM")
    hour_match = _HOUR_RANGE_RE.search(low)
    if hour_match or _has_keyword(low, "time window", "between", "இடையே"):
        if hour_match:
            h1 = _to_24h(int(hour_match.group(1)), hour_match.group(2))
            h2 = _to_24h(int(hour_match.group(3)), hour_match.group(4))
            # Determine anchor date from available case records when possible (no fabricated dates)
            anchor_date = None
            if repo is not None:
                recs = repo.list_normalized_records(case_id, record_types=["cdr_record"])
                for r in recs:
                    ts = r.get("event_timestamp")
                    if isinstance(ts, datetime):
                        anchor_date = ts.astimezone(timezone.utc).date()
                        break
            if anchor_date is not None:
                start_dt = datetime(anchor_date.year, anchor_date.month, anchor_date.day, h1, 0, tzinfo=timezone.utc)
                end_dt = datetime(anchor_date.year, anchor_date.month, anchor_date.day, h2, 0, tzinfo=timezone.utc)
                if end_dt < start_dt:
                    end_dt += timedelta(days=1)
                return (
                    "get_calls_in_time_window",
                    {
                        "case_id": case_id,
                        "start_time": start_dt,
                        "end_time": end_dt,
                        "record_types": ["cdr_record"],
                    },
                )
        return "retrieve_evidence_records", {"case_id": case_id, "record_type": "cdr_record", "limit": 25}

    # Specific phone number profile
    phone_match = _PHONE_RE.search(message)
    if phone_match and _has_keyword(
        low,
        "profile",
        "number",
        "activity",
        "call",
        "who",
        "details",
        "விவரம்",
        "எண்",
        "pathu",
    ):
        return "get_number_profile", {"case_id": case_id, "phone_number": phone_match.group(0).strip()}

    # General evidence / summary / bank / CDR retrieval
    if _has_keyword(
        low,
        "summary",
        "summarize",
        "evidence",
        "record",
        "cdr",
        "bank",
        "ipdr",
        "whatsapp",
        "caf",
        "next step",
        "investigate",
        "சுருக்கம்",
        "ஆதாரம்",
        "aduthu",
        "enna",
        "kaatu",
    ):
        rtype = None
        if _has_keyword(low, "bank", "transaction"):
            rtype = "bank_transaction"
        elif _has_keyword(low, "whatsapp"):
            rtype = "whatsapp_message"
        elif _has_keyword(low, "ipdr"):
            rtype = "ipdr_record"
        elif _has_keyword(low, "caf"):
            rtype = "caf_record"
        elif _has_keyword(low, "cdr", "call"):
            rtype = "cdr_record"
        return "retrieve_evidence_records", {"case_id": case_id, "record_type": rtype, "limit": 25}

    # Unsupported / out-of-scope question (do not invent evidence)
    return None, {}
