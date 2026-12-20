"""Configurable CSV/XLSX column mapping definitions and resolution helpers."""

import re
from typing import Any, Dict, List, Optional, Tuple


def normalize_column_name(col: str) -> str:
    """Normalize a header cell name for alias/mapping lookup."""
    return re.sub(r"\s+", "_", str(col).strip().lower())


# Default canonical-field -> ordered alias list for every tabular evidence category
DEFAULT_COLUMN_ALIASES: Dict[str, Dict[str, List[str]]] = {
    "cdr_csv": {
        "calling_number": ["calling_number", "calling_msisdn", "caller_id", "a_party"],
        "called_number": ["called_number", "called_msisdn", "callee_id", "b_party"],
        "call_timestamp": ["call_timestamp", "event_time", "timestamp", "start_time"],
        "call_duration_seconds": [
            "call_duration_seconds",
            "call_duration_sec",
            "duration_seconds",
            "duration",
        ],
        "call_type": ["call_type", "direction", "disposition"],
        "cell_tower_id": ["cell_tower_id", "tower_id", "cell_id"],
        "cell_tower_latitude": ["cell_tower_latitude", "tower_lat", "latitude"],
        "cell_tower_longitude": ["cell_tower_longitude", "tower_lon", "longitude"],
        "imei": ["imei"],
        "imsi": ["imsi"],
    },
    "ipdr_csv": {
        "subscriber_id": ["subscriber_id", "customer_id", "user_id"],
        "session_id": ["session_id", "flow_id"],
        "source_ip": ["source_ip", "src_ip", "orig_ip"],
        "destination_ip": ["destination_ip", "dst_ip", "dest_ip", "resp_ip"],
        "source_port": ["source_port", "src_port"],
        "destination_port": ["destination_port", "dst_port", "dest_port"],
        "protocol": ["protocol", "proto"],
        "start_timestamp": ["start_timestamp", "timestamp", "start_time"],
        "end_timestamp": ["end_timestamp", "end_time"],
        "duration_seconds": ["duration_seconds", "duration_s", "duration"],
        "bytes_uploaded": ["bytes_uploaded", "orig_bytes", "bytes_out"],
        "bytes_downloaded": ["bytes_downloaded", "resp_bytes", "bytes_in"],
        "total_bytes": ["bytes", "total_bytes"],
    },
    "bank_statement_csv": {
        "transaction_date": ["transaction_date", "txn_date", "date", "value_date"],
        "description": ["description", "narration", "particulars", "remarks"],
        "debit": ["debit", "debit_amount", "withdrawal"],
        "credit": ["credit", "credit_amount", "deposit"],
        "amount": ["transaction_amount", "amount"],
        "cr_dr": ["cr_dr", "type", "dr_cr"],
        "balance": ["balance", "available_balance", "closing_balance"],
        "transaction_id_or_utr": ["transaction_id", "utr", "ref_no", "reference_id"],
        "account_number": ["account_number", "account_id"],
    },
}

REQUIRED_FIELDS: Dict[str, List[str]] = {
    "cdr_csv": ["calling_number", "called_number", "call_timestamp", "call_duration_seconds"],
    "ipdr_csv": ["source_ip", "destination_ip", "protocol", "start_timestamp"],
    "bank_statement_csv": ["transaction_date", "description"],  # plus at least one of debit/credit/amount
}


def resolve_column_mapping(
    category: str,
    fieldnames: List[str],
    custom_mapping: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, Optional[str]], List[str], List[str]]:
    """Resolve canonical field names to actual CSV/XLSX header names.

    `custom_mapping` maps canonical_field -> source_column_name (str) or priority list[str].
    Custom mappings always take precedence over built-in aliases.

    Returns:
        (resolved_map, missing_required_fields, unmapped_source_columns)
    """
    alias_defs = DEFAULT_COLUMN_ALIASES.get(category, {})
    col_map = {normalize_column_name(c): c for c in fieldnames if c is not None and str(c).strip()}

    resolved: Dict[str, Optional[str]] = {}
    used_source_cols: set[str] = set()

    # Combine canonical keys from built-in defaults and any user-supplied keys
    all_keys = list(alias_defs.keys())
    if custom_mapping:
        for k in custom_mapping.keys():
            if k not in all_keys:
                all_keys.append(k)

    for canonical in all_keys:
        matched: Optional[str] = None
        if custom_mapping and canonical in custom_mapping:
            override = custom_mapping[canonical]
            candidates = [override] if isinstance(override, str) else list(override or [])
            for cand in candidates:
                norm = normalize_column_name(cand)
                if norm in col_map:
                    matched = col_map[norm]
                    break
        if matched is None:
            for alias in alias_defs.get(canonical, []):
                norm = normalize_column_name(alias)
                if norm in col_map:
                    matched = col_map[norm]
                    break
        resolved[canonical] = matched
        if matched is not None:
            used_source_cols.add(matched)

    missing_required: List[str] = []
    for req in REQUIRED_FIELDS.get(category, []):
        if not resolved.get(req):
            missing_required.append(req)
    if category == "bank_statement_csv":
        if not (resolved.get("debit") or resolved.get("credit") or resolved.get("amount")):
            missing_required.append("debit|credit|amount")

    unmapped = [c for c in fieldnames if c is not None and c not in used_source_cols]
    return resolved, missing_required, unmapped


def validate_custom_mapping(
    category: str,
    custom_mapping: Dict[str, Any],
) -> List[str]:
    """Return validation error messages for a user-provided column mapping dict."""
    errors: List[str] = []
    if category not in DEFAULT_COLUMN_ALIASES and category != "xlsx":
        errors.append(f"Unsupported category '{category}' for column mapping.")
        return errors
    seen_targets: Dict[str, str] = {}
    for canonical, source in custom_mapping.items():
        if not isinstance(canonical, str) or not canonical.strip():
            errors.append("Canonical field name must be a non-empty string.")
            continue
        if isinstance(source, str):
            if not source.strip():
                errors.append(f"Source column for '{canonical}' cannot be empty.")
                continue
            norm = normalize_column_name(source)
            if norm in seen_targets:
                errors.append(
                    f"Source column '{source}' is mapped twice ('{seen_targets[norm]}' and '{canonical}')."
                )
            else:
                seen_targets[norm] = canonical
        elif isinstance(source, list):
            if not source or not all(isinstance(x, str) and x.strip() for x in source):
                errors.append(f"Alias list for '{canonical}' must contain non-empty strings.")
        else:
            errors.append(f"Mapping value for '{canonical}' must be a string or list of strings.")
    return errors
