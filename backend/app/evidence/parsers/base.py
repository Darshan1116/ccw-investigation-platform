"""Base dataclass and shared timestamp/validation utilities for parsers."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional


@dataclass
class ParseResult:
    parser_name: str
    parser_version: str
    processing_status: str  # success, partial, failed, unsupported
    extracted_record_count: int
    extracted_data: Optional[Dict[str, Any]]
    warnings: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)


def parse_timestamp_flexible(value: str, formats: Optional[List[str]] = None) -> Optional[datetime]:
    """Parse common ISO-8601 and investigation log timestamp formats without guessing."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None

    candidates = formats or [
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M:%S.%f",
        "%d/%m/%Y %H:%M:%S",
        "%d/%m/%Y, %H:%M",
        "%d-%m-%Y %H:%M:%S",
        "%d/%m/%Y",
        "%Y-%m-%d",
        "%d-%m-%Y",
    ]
    for fmt in candidates:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    try:
        if text.endswith("Z"):
            return datetime.fromisoformat(text.replace("Z", "+00:00"))
        return datetime.fromisoformat(text)
    except ValueError:
        return None
