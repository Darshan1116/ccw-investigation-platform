"""Case-specific AI investigation chat service (Milestones 2 & 4).

Orchestrates:
1. Session creation/validation (strictly isolated to the authorized case).
2. Deterministic intent routing to allow-listed Member 2 tools.
3. Local-only LLM generation with strict grounding instructions (English/Tamil/Tanglish).
4. Graceful deterministic summary fallback when Ollama is offline (never fabricates data).
5. Repository-backed citation validation and grounding status classification.
6. Persistence of chat_sessions, chat_messages, model_sessions, and audit_events.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any
from uuid import UUID

from app.ai.citations import validate_citations
from app.ai.repository import AIRepository
from app.ai.runtime import AIRuntimeError, BaseLLMProvider, LLMMessage
from app.ai.schemas import ChatResponse, GroundingStatus
from app.ai.tools import execute_tool, select_tool_for_question
from app.core.errors import ForbiddenError, NotFoundError

logger = logging.getLogger(__name__)

_SYSTEM_PROMPT = (
    "You are an offline Cybercrime Investigation Support Assistant for law enforcement. "
    "RULES: "
    "(1) Answer strictly from the provided deterministic tool output. "
    "(2) Never invent phone numbers, amounts, timestamps, statistics, or citations. "
    "(3) If the tool output does not contain evidence to answer the question, state clearly "
    "that the available evidence does not establish it. "
    "(4) Never declare guilt, accuse anyone, or authorize police/legal actions. "
    "(5) Describe correlations strictly as investigative leads requiring officer verification. "
    "(6) Respond in the same language style requested by the officer (English, Tamil, or Tanglish)."
)


def _deterministic_summary(
    tool_name: str, result: dict[str, Any], language: str
) -> str:
    """Produce a concise factual summary directly from Member 2 tool output."""
    low_lang = language.lower()
    if tool_name == "get_top_contacts":
        contacts = result.get("contacts") or []
        if not contacts:
            return (
                "No CDR call records are available in this case to rank top contacts."
                if low_lang != "ta"
                else "இந்த வழக்கில் அதிக தொடர்புகளைக் கணக்கிட CDR அழைப்புப் பதிவுகள் இல்லை."
            )
        lines = [
            f"{idx}. {c['contact_number']} — {c['call_count']} calls ({c['total_duration_seconds']}s)"
            for idx, c in enumerate(contacts, start=1)
        ]
        header = (
            f"Top {len(contacts)} contacts from verified CDR analytics "
            f"({result.get('total_calls_analyzed', 0)} calls analyzed):"
        )
        return header + "\n" + "\n".join(lines)

    if tool_name == "get_number_profile":
        total = result.get("total_calls", 0)
        if total == 0 and not result.get("caf_profiles") and result.get("whatsapp_mentions_count", 0) == 0:
            return (
                f"No records were found for {result.get('phone_number')} in the available case evidence."
            )
        return (
            f"Activity profile for {result.get('phone_number')}: "
            f"{total} calls (incoming={result.get('incoming_calls', 0)}, "
            f"outgoing={result.get('outgoing_calls', 0)}, missed={result.get('missed_calls', 0)}), "
            f"total duration {result.get('total_duration_seconds', 0)}s, "
            f"{result.get('unique_contacts_count', 0)} unique contacts, "
            f"CAF matches={len(result.get('caf_profiles') or [])}, "
            f"WhatsApp mentions={result.get('whatsapp_mentions_count', 0)}."
        )

    if tool_name == "get_calls_in_time_window":
        total = result.get("total_events", 0)
        if total == 0:
            return (
                f"No events were found between {result.get('start_time')} and {result.get('end_time')}."
            )
        events = result.get("events") or []
        lines = [f"- {ev['event_timestamp']}: {ev['summary']}" for ev in events[:10]]
        return (
            f"Found {total} event(s) between {result.get('start_time')} and {result.get('end_time')}:\n"
            + "\n".join(lines)
        )

    if tool_name == "match_call_to_bank":
        matches = result.get("matches") or []
        if not matches:
            return (
                "No temporal correlations were found between CDR calls and bank transactions "
                f"within {result.get('window_minutes', 30)} minutes."
            )
        lines = [
            f"- {m['calling_number']} -> {m['called_number']} ({m['relation']}, delta={m['delta_seconds']}s, "
            f"debit={m.get('debit')}, credit={m.get('credit')}, utr={m.get('utr')})"
            for m in matches[:10]
        ]
        note = result.get("note", "Temporal correlation indicates proximity in time only.")
        return (
            f"Found {result.get('total_matches', len(matches))} call-to-bank temporal correlation(s):\n"
            + "\n".join(lines)
            + f"\nNote: {note}"
        )

    if tool_name == "find_common_identifiers":
        links = result.get("links") or []
        if not links:
            return (
                f"Checked {result.get('authorized_cases_checked', 0)} authorized sibling case(s); "
                "no shared identifiers were found."
            )
        lines = [
            f"- {lk['indicator_type']} '{lk['indicator_value']}' shared with "
            f"{lk.get('linked_crime_number') or lk['linked_case_id']}"
            for lk in links[:10]
        ]
        note = result.get("note", "Shared identifiers indicate leads requiring officer validation.")
        return (
            f"Found {result.get('total_links', len(links))} shared identifier lead(s) "
            f"across authorized cases:\n" + "\n".join(lines) + f"\nNote: {note}"
        )

    if tool_name == "retrieve_evidence_records":
        total = result.get("total", 0)
        returned = result.get("returned", 0)
        if total == 0:
            return "No matching evidence records are available in this case."
        return (
            f"Retrieved {returned} of {total} matching normalized evidence record(s) "
            "from the authorized case store. See citations below for exact source references."
        )

    return "Tool execution completed; see validated citations below."


def process_chat_message(
    *,
    case_id: UUID,
    actor: Any,
    message: str,
    language: str,
    session_id: UUID | None,
    repo: AIRepository,
    provider: BaseLLMProvider,
) -> ChatResponse:
    """Handle one case-isolated, evidence-grounded officer chat turn."""
    # Validate or create chat session strictly bound to `case_id`
    if session_id is not None:
        session = repo.get_chat_session(session_id)
        if session is None:
            raise NotFoundError(code="SESSION_NOT_FOUND", message="Chat session not found.")
        if session["case_id"] != str(case_id):
            repo.audit(
                user_id=actor.id,
                case_id=case_id,
                event_type="PERMISSION_DENIED",
                details={"reason": "cross_case_session_access", "session_id": str(session_id)},
                source_reference="POST /api/ai/chat",
            )
            raise ForbiddenError("Chat session does not belong to the requested case.")
    else:
        session = repo.create_chat_session(
            case_id=case_id,
            created_by=actor.id,
            title=message.strip()[:80],
            language=language,
        )

    sess_uuid = UUID(session["id"])

    # Persist officer's message first
    repo.add_chat_message(
        session_id=sess_uuid,
        case_id=case_id,
        user_id=actor.id,
        role="user",
        content=message.strip(),
        language=language,
        grounding_status="not_applicable",
    )

    # Select allow-listed tool deterministically
    tool_name, tool_args = select_tool_for_question(message, case_id=case_id, repo=repo)

    if tool_name is None:
        answer = (
            "The available case evidence and investigation tools do not establish an answer "
            "to this question. Please ask about imported evidence (e.g., top contacts, "
            "phone number profile, time window calls, call-to-bank correlations, cross-case "
            "identifiers, or a case summary)."
        )
        grounding_status: GroundingStatus = "unsupported"
        assistant_msg = repo.add_chat_message(
            session_id=sess_uuid,
            case_id=case_id,
            user_id=None,
            role="assistant",
            content=answer,
            language=language,
            citations=[],
            grounding_status=grounding_status,
            model_name="policy-guard",
        )
        repo.audit(
            user_id=actor.id,
            case_id=case_id,
            event_type="AI_CHAT_UNSUPPORTED",
            details={"session_id": str(sess_uuid), "language": language},
            source_reference="POST /api/ai/chat",
        )
        return ChatResponse(
            session_id=str(sess_uuid),
            message_id=assistant_msg["id"],
            case_id=str(case_id),
            answer=answer,
            language=language,
            tool_used=None,
            tool_args=None,
            citations=[],
            rejected_citations_count=0,
            grounding_status=grounding_status,
            model_used="policy-guard",
            llm_available=True,
        )

    # Execute allow-listed Member 2 tool strictly scoped to `case_id`
    exec_result = execute_tool(
        tool_name,
        tool_args,
        repo=repo,
        actor=actor,
        authorized_case_id=case_id,
    )

    # Validate citations directly against persisted case records & tool output
    candidate_refs = [
        {**ref, "case_id": str(case_id)} for ref in exec_result.source_refs[:50]
    ]
    validated_cites, rejected_count, grounding_status = validate_citations(
        case_id=case_id,
        candidate_refs=candidate_refs,
        returned_refs=exec_result.source_refs,
        repo=repo,
    )

    # Compact tool JSON to pass to local LLM (never exposes other cases or secrets)
    compact_tool_payload = json.dumps(
        exec_result.result, ensure_ascii=False, default=str
    )[:6000]
    fallback_text = _deterministic_summary(tool_name, exec_result.result, language)

    llm_available = True
    model_used = provider.configured_model
    answer = fallback_text
    t0 = time.monotonic()

    if not validated_cites:
        # No supporting records exist — never ask LLM to speculate
        answer = (
            "The available case evidence does not establish this finding. "
            + fallback_text
        )
        grounding_status = "unsupported"
        model_used = "deterministic-grounding"
    else:
        prompt = (
            f"Officer language: {language}\n"
            f"Officer question: {message.strip()}\n"
            f"Verified tool ({tool_name}) output:\n{compact_tool_payload}\n\n"
            "Write a clear, concise, factual investigation-support answer using ONLY "
            "the numbers and facts above. Do not invent citations or infer guilt."
        )
        try:
            llm_resp = provider.chat(
                [
                    LLMMessage(role="system", content=_SYSTEM_PROMPT),
                    LLMMessage(role="user", content=prompt),
                ],
                temperature=0.1,
            )
            latency_ms = int((time.monotonic() - t0) * 1000)
            answer = llm_resp.content.strip() or fallback_text
            model_used = llm_resp.model
            repo.log_model_session(
                case_id=case_id,
                user_id=actor.id,
                provider=llm_resp.provider,
                model_name=llm_resp.model,
                purpose="chat",
                status="success",
                latency_ms=latency_ms,
            )
        except AIRuntimeError as exc:
            latency_ms = int((time.monotonic() - t0) * 1000)
            llm_available = False
            model_used = "deterministic-fallback"
            answer = (
                f"{fallback_text}\n\n"
                "(Note: Local LLM runtime is currently unavailable; showing verified "
                "deterministic analytics output directly.)"
            )
            repo.log_model_session(
                case_id=case_id,
                user_id=actor.id,
                provider=provider.provider_name,
                model_name=provider.configured_model,
                purpose="chat",
                status="fallback",
                latency_ms=latency_ms,
                error_code=exc.code,
            )
            logger.warning("LLM unavailable during chat; used deterministic analytics summary.")

    cites_dicts = [c.model_dump() for c in validated_cites]
    assistant_msg = repo.add_chat_message(
        session_id=sess_uuid,
        case_id=case_id,
        user_id=None,
        role="assistant",
        content=answer,
        language=language,
        tool_name=tool_name,
        tool_args=exec_result.validated_args,
        tool_result_summary={"source_refs_count": len(exec_result.source_refs)},
        citations=cites_dicts,
        grounding_status=grounding_status,
        model_name=model_used,
    )

    repo.audit(
        user_id=actor.id,
        case_id=case_id,
        event_type="AI_CHAT_COMPLETED",
        details={
            "session_id": str(sess_uuid),
            "tool_used": tool_name,
            "grounding_status": grounding_status,
            "citation_count": len(validated_cites),
            "rejected_citations_count": rejected_count,
            "llm_available": llm_available,
        },
        source_reference="POST /api/ai/chat",
    )

    return ChatResponse(
        session_id=str(sess_uuid),
        message_id=assistant_msg["id"],
        case_id=str(case_id),
        answer=answer,
        language=language,
        tool_used=tool_name,
        tool_args=exec_result.validated_args,
        citations=validated_cites,
        rejected_citations_count=rejected_count,
        grounding_status=grounding_status,
        model_used=model_used,
        llm_available=llm_available,
    )
