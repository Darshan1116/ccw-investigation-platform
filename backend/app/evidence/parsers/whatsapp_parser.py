"""WhatsApp TXT export parser supporting multiline messages, system events, and line traceability."""

import re
from typing import Any, Dict, List, Optional

from app.evidence.config import PARSER_VERSIONS
from app.evidence.parsers.base import ParseResult, parse_timestamp_flexible

MSG_HEADER_RE = re.compile(
    r"^\[?(\d{1,2}[/-]\d{1,2}[/-]\d{2,4},?\s+\d{1,2}:\d{2}(?::\d{2})?(?:\s?[apAP][mM])?)\]?\s[-–]\s(.*)$"
)
MEDIA_ATTACHED_RE = re.compile(r"^([^\s].+?)\s+\(file attached\)$", re.IGNORECASE)

TS_FORMATS = [
    "%d/%m/%Y, %H:%M",
    "%d/%m/%Y, %H:%M:%S",
    "%d/%m/%y, %H:%M",
    "%d/%m/%y, %H:%M:%S",
    "%d/%m/%Y, %I:%M %p",
    "%d/%m/%y, %I:%M %p",
    "%m/%d/%y, %I:%M %p",
    "%m/%d/%Y, %H:%M",
    "%Y-%m-%d %H:%M:%S",
]


def _classify_message_body(body: str) -> tuple[Optional[str], Optional[str], bool]:
    stripped = body.strip()
    if stripped in ("<Media omitted>", "image omitted", "video omitted", "audio omitted", "document omitted"):
        return "media_omitted", None, False
    m = MEDIA_ATTACHED_RE.match(stripped)
    if m:
        return "file_attached", m.group(1), False
    if stripped in ("This message was deleted", "You deleted this message"):
        return None, None, True
    return None, None, False


def parse_whatsapp(filename: str, data: bytes) -> ParseResult:
    """Parse WhatsApp TXT export lines into structured timeline events with line numbers."""
    parser_name = "whatsapp_parser"
    version = PARSER_VERSIONS[parser_name]
    warnings: List[str] = []
    errors: List[str] = []

    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", errors="replace")
        warnings.append("Input decoded with cp1252 fallback instead of UTF-8")

    lines = text.splitlines()
    entries: List[Dict[str, Any]] = []
    orphan_lines: List[str] = []
    invalid_ts_count = 0

    for line_no, raw_line in enumerate(lines, start=1):
        clean_line = raw_line.replace("\u200e", "").replace("\u200f", "")
        match = MSG_HEADER_RE.match(clean_line)
        if match:
            ts_raw, body = match.group(1).strip(), match.group(2)
            dt = parse_timestamp_flexible(ts_raw, TS_FORMATS)
            row_errors: List[str] = []
            if dt is None:
                invalid_ts_count += 1
                msg = f"unparseable WhatsApp timestamp '{ts_raw}'"
                row_errors.append(msg)
                errors.append(f"Line {line_no}: {msg}")

            if ": " in body:
                sender, msg_text = body.split(": ", 1)
                media_type, media_file, is_deleted = _classify_message_body(msg_text)
                entries.append(
                    {
                        "entry_index": len(entries) + 1,
                        "source_line_start": line_no,
                        "source_line_end": line_no,
                        "entry_type": "user_message",
                        "timestamp_raw": ts_raw,
                        "timestamp_iso": dt.isoformat() if dt else None,
                        "sender": sender.strip(),
                        "message": msg_text,
                        "is_multiline": False,
                        "media_type": media_type,
                        "media_filename": media_file,
                        "is_deleted": is_deleted,
                        "is_valid": len(row_errors) == 0,
                        "row_errors": row_errors,
                    }
                )
            else:
                entries.append(
                    {
                        "entry_index": len(entries) + 1,
                        "source_line_start": line_no,
                        "source_line_end": line_no,
                        "entry_type": "system_notification",
                        "timestamp_raw": ts_raw,
                        "timestamp_iso": dt.isoformat() if dt else None,
                        "sender": None,
                        "message": body.strip(),
                        "is_multiline": False,
                        "media_type": None,
                        "media_filename": None,
                        "is_deleted": False,
                        "is_valid": len(row_errors) == 0,
                        "row_errors": row_errors,
                    }
                )
        else:
            if entries:
                prev = entries[-1]
                prev["message"] = f"{prev['message']}\n{clean_line}"
                prev["is_multiline"] = True
                prev["source_line_end"] = line_no
            elif clean_line.strip():
                orphan_lines.append(f"Line {line_no}: {clean_line[:80]}")

    if orphan_lines:
        warnings.append(f"{len(orphan_lines)} leading non-timestamped line(s) preceded first WhatsApp entry")

    if not entries:
        return ParseResult(
            parser_name=parser_name,
            parser_version=version,
            processing_status="failed",
            extracted_record_count=0,
            extracted_data={"orphan_lines": orphan_lines},
            warnings=warnings,
            errors=["No valid WhatsApp timestamped messages or notifications found"],
        )

    participants = sorted({e["sender"] for e in entries if e["sender"]})
    user_count = sum(1 for e in entries if e["entry_type"] == "user_message")
    system_count = sum(1 for e in entries if e["entry_type"] == "system_notification")
    multiline_count = sum(1 for e in entries if e["is_multiline"])
    media_count = sum(1 for e in entries if e["media_type"] is not None)

    status = "partial" if invalid_ts_count > 0 else "success"
    return ParseResult(
        parser_name=parser_name,
        parser_version=version,
        processing_status=status,
        extracted_record_count=len(entries),
        extracted_data={
            "participant_count": len(participants),
            "participants": participants,
            "user_message_count": user_count,
            "system_notification_count": system_count,
            "multiline_message_count": multiline_count,
            "media_placeholder_count": media_count,
            "valid_record_count": len(entries) - invalid_ts_count,
            "invalid_record_count": invalid_ts_count,
            "messages": entries,
        },
        warnings=warnings,
        errors=errors,
    )
