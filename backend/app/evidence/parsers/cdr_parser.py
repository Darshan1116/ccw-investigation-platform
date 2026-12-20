"""Call Detail Record (CDR) CSV parser and validator with configurable column mapping."""

import csv
import io
from typing import Any, Dict, List, Optional

from app.evidence.column_mapping import resolve_column_mapping
from app.evidence.config import PARSER_VERSIONS
from app.evidence.parsers.base import ParseResult, parse_timestamp_flexible


def parse_cdr(
    filename: str,
    data: bytes,
    column_mapping: Optional[Dict[str, Any]] = None,
) -> ParseResult:
    """Parse and validate CDR CSV records into canonical JSON with source traceability."""
    parser_name = "cdr_parser"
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
            errors=["CDR CSV contains no header row"],
        )

    resolved, missing_required, unmapped_cols = resolve_column_mapping(
        "cdr_csv", list(reader.fieldnames), custom_mapping=column_mapping
    )
    c_calling = resolved.get("calling_number")
    c_called = resolved.get("called_number")
    c_time = resolved.get("call_timestamp")
    c_dur = resolved.get("call_duration_seconds")
    c_type = resolved.get("call_type")
    c_tower = resolved.get("cell_tower_id")
    c_lat = resolved.get("cell_tower_latitude")
    c_lon = resolved.get("cell_tower_longitude")
    c_imei = resolved.get("imei")
    c_imsi = resolved.get("imsi")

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
            errors=[f"Missing required CDR column(s): {', '.join(missing_required)}"],
        )

    optional_absent = [
        name
        for name, col in [
            ("call_type", c_type),
            ("cell_tower_id", c_tower),
            ("cell_tower_latitude", c_lat),
            ("cell_tower_longitude", c_lon),
            ("imei", c_imei),
            ("imsi", c_imsi),
        ]
        if col is None
    ]
    if optional_absent:
        warnings.append(
            f"Optional CDR field(s) absent in source; set to null: {', '.join(optional_absent)}"
        )

    records: List[Dict[str, Any]] = []
    invalid_rows = 0

    for idx, row in enumerate(reader, start=1):
        calling_val = (row.get(c_calling) or "").strip() or None  # type: ignore[arg-type]
        called_val = (row.get(c_called) or "").strip() or None  # type: ignore[arg-type]
        ts_raw = (row.get(c_time) or "").strip()  # type: ignore[arg-type]
        dur_raw = (row.get(c_dur) or "").strip()  # type: ignore[arg-type]

        row_errors: List[str] = []
        if not calling_val:
            row_errors.append("missing calling_number")
        if not called_val:
            row_errors.append("missing called_number")

        dt = parse_timestamp_flexible(ts_raw)
        if dt is None:
            row_errors.append(f"invalid call_timestamp '{ts_raw}'")

        dur_val: Optional[int] = None
        try:
            dur_num = float(dur_raw)
            if dur_num < 0:
                row_errors.append(f"negative call_duration_seconds ({dur_raw})")
            else:
                dur_val = int(dur_num) if dur_num.is_integer() else int(round(dur_num))
        except (ValueError, TypeError):
            row_errors.append(f"invalid call_duration_seconds '{dur_raw}'")

        lat_val: Optional[float] = None
        if c_lat and (row.get(c_lat) or "").strip():
            try:
                lat_f = float(row[c_lat])
                if -90.0 <= lat_f <= 90.0:
                    lat_val = lat_f
                else:
                    row_errors.append(f"latitude out of range ({lat_f})")
            except ValueError:
                row_errors.append(f"invalid latitude '{row.get(c_lat)}'")

        lon_val: Optional[float] = None
        if c_lon and (row.get(c_lon) or "").strip():
            try:
                lon_f = float(row[c_lon])
                if -180.0 <= lon_f <= 180.0:
                    lon_val = lon_f
                else:
                    row_errors.append(f"longitude out of range ({lon_f})")
            except ValueError:
                row_errors.append(f"invalid longitude '{row.get(c_lon)}'")

        if row_errors:
            invalid_rows += 1
            errors.append(f"Row {idx}: {'; '.join(row_errors)}")

        records.append(
            {
                "row_number": idx,
                "source_line_number": idx + 1,
                "calling_number": calling_val,
                "called_number": called_val,
                "call_timestamp": dt.isoformat() if dt else ts_raw or None,
                "call_duration_seconds": dur_val,
                "call_type": ((row.get(c_type) or "").strip().lower() or None) if c_type else None,
                "cell_tower_id": ((row.get(c_tower) or "").strip() or None) if c_tower else None,
                "cell_tower_latitude": lat_val,
                "cell_tower_longitude": lon_val,
                "imei": ((row.get(c_imei) or "").strip() or None) if c_imei else None,
                "imsi": ((row.get(c_imsi) or "").strip() or None) if c_imsi else None,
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
            errors=["CDR CSV contains headers but zero data rows"],
        )

    if invalid_rows == len(records):
        status = "failed"
    elif invalid_rows > 0:
        status = "partial"
        warnings.append(f"{invalid_rows} of {len(records)} CDR rows failed validation")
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
