"""Internet Protocol Detail Record (IPDR) CSV parser and validator with configurable mapping."""

import csv
import io
import ipaddress
from typing import Any, Dict, List, Optional

from app.evidence.column_mapping import resolve_column_mapping
from app.evidence.config import PARSER_VERSIONS
from app.evidence.parsers.base import ParseResult, parse_timestamp_flexible


def _parse_int(val: Optional[str]) -> Optional[int]:
    if val is None:
        return None
    s = str(val).strip()
    if not s:
        return None
    f = float(s)
    return int(f)


def parse_ipdr(
    filename: str,
    data: bytes,
    column_mapping: Optional[Dict[str, Any]] = None,
) -> ParseResult:
    """Parse and validate IPDR CSV session records into canonical JSON with traceability."""
    parser_name = "ipdr_parser"
    version = PARSER_VERSIONS[parser_name]
    warnings: List[str] = []
    errors: List[str] = []

    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", errors="replace")
        warnings.append("Input decoded with cp1252 fallback instead of UTF-8")

    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        return ParseResult(
            parser_name=parser_name,
            parser_version=version,
            processing_status="failed",
            extracted_record_count=0,
            extracted_data=None,
            errors=["IPDR CSV contains no header row"],
        )

    resolved, missing_required, unmapped_cols = resolve_column_mapping(
        "ipdr_csv", list(reader.fieldnames), custom_mapping=column_mapping
    )
    c_sub = resolved.get("subscriber_id")
    c_ses = resolved.get("session_id")
    c_sip = resolved.get("source_ip")
    c_dip = resolved.get("destination_ip")
    c_sport = resolved.get("source_port")
    c_dport = resolved.get("destination_port")
    c_proto = resolved.get("protocol")
    c_start = resolved.get("start_timestamp")
    c_end = resolved.get("end_timestamp")
    c_dur = resolved.get("duration_seconds")
    c_up = resolved.get("bytes_uploaded")
    c_down = resolved.get("bytes_downloaded")
    c_total_bytes = resolved.get("total_bytes")

    if missing_required:
        return ParseResult(
            parser_name=parser_name,
            parser_version=version,
            processing_status="failed",
            extracted_record_count=0,
            extracted_data={
                "detected_columns": list(reader.fieldnames),
                "resolved_column_mapping": resolved,
            },
            errors=[f"Missing required IPDR column(s): {', '.join(missing_required)}"],
        )

    absent_fields = [
        name
        for name, col in [
            ("subscriber_id", c_sub),
            ("session_id", c_ses),
            ("source_port", c_sport),
            ("destination_port", c_dport),
            ("end_timestamp", c_end),
            ("duration_seconds", c_dur),
        ]
        if col is None
    ]
    if absent_fields:
        warnings.append(
            f"IPDR field(s) absent in source; set to null: {', '.join(absent_fields)}"
        )

    records: List[Dict[str, Any]] = []
    invalid_rows = 0

    for idx, row in enumerate(reader, start=1):
        row_errors: List[str] = []
        sip_raw = (row.get(c_sip) or "").strip()  # type: ignore[arg-type]
        dip_raw = (row.get(c_dip) or "").strip()  # type: ignore[arg-type]
        proto_val = (row.get(c_proto) or "").strip().upper() or None  # type: ignore[arg-type]
        start_raw = (row.get(c_start) or "").strip()  # type: ignore[arg-type]
        end_raw = (row.get(c_end) or "").strip() if c_end else ""

        for label, ip_str in [("source_ip", sip_raw), ("destination_ip", dip_raw)]:
            try:
                ipaddress.ip_address(ip_str)
            except ValueError:
                row_errors.append(f"invalid {label} '{ip_str}'")

        if not proto_val:
            row_errors.append("missing protocol")

        start_dt = parse_timestamp_flexible(start_raw)
        if start_dt is None:
            row_errors.append(f"invalid start_timestamp '{start_raw}'")

        end_dt = None
        if c_end and end_raw:
            end_dt = parse_timestamp_flexible(end_raw)
            if end_dt is None:
                row_errors.append(f"invalid end_timestamp '{end_raw}'")
            elif start_dt and end_dt < start_dt:
                row_errors.append("end_timestamp precedes start_timestamp")

        sport_val: Optional[int] = None
        if c_sport and (row.get(c_sport) or "").strip():
            try:
                sport_val = _parse_int(row[c_sport])
                if sport_val is not None and not (0 <= sport_val <= 65535):
                    row_errors.append(f"source_port out of range ({sport_val})")
            except ValueError:
                row_errors.append(f"invalid source_port '{row.get(c_sport)}'")

        dport_val: Optional[int] = None
        if c_dport and (row.get(c_dport) or "").strip():
            try:
                dport_val = _parse_int(row[c_dport])
                if dport_val is not None and not (0 <= dport_val <= 65535):
                    row_errors.append(f"destination_port out of range ({dport_val})")
            except ValueError:
                row_errors.append(f"invalid destination_port '{row.get(c_dport)}'")

        dur_val: Optional[float] = None
        if c_dur and (row.get(c_dur) or "").strip():
            try:
                dur_val = float(row[c_dur])
                if dur_val < 0:
                    row_errors.append(f"negative duration_seconds ({dur_val})")
            except ValueError:
                row_errors.append(f"invalid duration_seconds '{row.get(c_dur)}'")

        up_val: Optional[int] = None
        down_val: Optional[int] = None
        total_val: Optional[int] = None

        if c_up and (row.get(c_up) or "").strip():
            try:
                up_val = _parse_int(row[c_up])
                if up_val is not None and up_val < 0:
                    row_errors.append(f"negative bytes_uploaded ({up_val})")
            except ValueError:
                row_errors.append(f"invalid bytes_uploaded '{row.get(c_up)}'")

        if c_down and (row.get(c_down) or "").strip():
            try:
                down_val = _parse_int(row[c_down])
                if down_val is not None and down_val < 0:
                    row_errors.append(f"negative bytes_downloaded ({down_val})")
            except ValueError:
                row_errors.append(f"invalid bytes_downloaded '{row.get(c_down)}'")

        if c_total_bytes and (row.get(c_total_bytes) or "").strip():
            try:
                total_val = _parse_int(row[c_total_bytes])
            except ValueError:
                row_errors.append(f"invalid bytes '{row.get(c_total_bytes)}'")
        elif up_val is not None or down_val is not None:
            total_val = (up_val or 0) + (down_val or 0)

        if row_errors:
            invalid_rows += 1
            errors.append(f"Row {idx}: {'; '.join(row_errors)}")

        records.append(
            {
                "row_number": idx,
                "source_line_number": idx + 1,
                "subscriber_id": ((row.get(c_sub) or "").strip() or None) if c_sub else None,
                "session_id": ((row.get(c_ses) or "").strip() or None) if c_ses else None,
                "source_ip": sip_raw or None,
                "destination_ip": dip_raw or None,
                "source_port": sport_val,
                "destination_port": dport_val,
                "protocol": proto_val,
                "start_timestamp": start_dt.isoformat() if start_dt else start_raw or None,
                "end_timestamp": end_dt.isoformat() if end_dt else (end_raw or None),
                "duration_seconds": dur_val,
                "bytes_uploaded": up_val,
                "bytes_downloaded": down_val,
                "total_bytes": total_val,
                "is_valid": len(row_errors) == 0,
                "row_errors": row_errors,
            }
        )

    if len(records) == 0:
        return ParseResult(
            parser_name=parser_name,
            parser_version=version,
            processing_status="failed",
            extracted_record_count=0,
            extracted_data={"records": []},
            warnings=warnings,
            errors=["IPDR CSV contains headers but zero data rows"],
        )

    if invalid_rows == len(records):
        status = "failed"
    elif invalid_rows > 0:
        status = "partial"
        warnings.append(f"{invalid_rows} of {len(records)} IPDR rows failed validation")
    else:
        status = "success"

    return ParseResult(
        parser_name=parser_name,
        parser_version=version,
        processing_status=status,
        extracted_record_count=len(records),
        extracted_data={
            "source_columns": list(reader.fieldnames),
            "resolved_column_mapping": resolved,
            "unmapped_columns": unmapped_cols,
            "valid_record_count": len(records) - invalid_rows,
            "invalid_record_count": invalid_rows,
            "records": records,
        },
        warnings=warnings,
        errors=errors,
    )
