"""Read-only, source-traceable analytics engine for Module 2.

Operates on normalized record dicts so the exact same verified logic powers
PostgreSQL-backed API endpoints and deterministic unit/ground-truth tests.
No guilt attribution or AI speculation is performed — strictly factual aggregation and correlation.
"""

from collections import Counter, defaultdict
from datetime import datetime, timezone
import re
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from app.evidence.parsers.base import parse_timestamp_flexible

_DIGITS_ONLY_RE = re.compile(r"\D+")


def normalize_phone_number(raw: Optional[str]) -> str:
    """Normalize a phone number for comparison (strip formatting; preserve leading '+')."""
    if not raw:
        return ""
    s = str(raw).strip()
    digits = _DIGITS_ONLY_RE.sub("", s)
    if not digits:
        return ""
    return f"+{digits}" if s.startswith("+") else digits


def phone_digits(raw: Optional[str]) -> str:
    """Return digits-only representation for robust matching across '+91-55500-00101' and '915550000101'."""
    if not raw:
        return ""
    return _DIGITS_ONLY_RE.sub("", str(raw))


def phones_match(a: Optional[str], b: Optional[str]) -> bool:
    """Return True when two phone numbers represent the same MSISDN."""
    da, db = phone_digits(a), phone_digits(b)
    if not da or not db:
        return False
    if da == db:
        return True
    # Match last 10 digits when one side carries a country code (e.g., 91 + 10 digits)
    if len(da) >= 10 and len(db) >= 10 and da[-10:] == db[-10:]:
        return True
    return False


def _parse_utc(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    if isinstance(value, str) and value.strip():
        dt = parse_timestamp_flexible(value)
        if dt is None:
            return None
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    return None


def _source_ref(rec: Dict[str, Any]) -> Dict[str, Any]:
    raw_record_id = rec.get("id")
    raw_file_id = rec.get("evidence_record_id")
    record_id_str = (
        str(raw_record_id) if raw_record_id is not None and str(raw_record_id) != "" else None
    )
    file_id_str = (
        str(raw_file_id) if raw_file_id is not None and str(raw_file_id) != "" else None
    )
    source_row = rec.get("source_row")
    return {
        "record_id": record_id_str,
        "evidence_record_id": file_id_str or "",
        "evidence_file_id": file_id_str,
        "record_type": str(rec.get("record_type", "")),
        "source_file": str(rec.get("source_file", "")),
        "source_sheet": rec.get("source_sheet"),
        "source_page": rec.get("source_page"),
        "source_row": source_row,
        "row_number": source_row,
        "source_sha256": str(rec.get("source_sha256", "")),
    }


def _in_range(ts: Optional[datetime], start: Optional[datetime], end: Optional[datetime]) -> bool:
    if start is None and end is None:
        return True
    if ts is None:
        return False
    if start is not None and ts < start:
        return False
    if end is not None and ts > end:
        return False
    return True


def _record_event_ts(rec: Dict[str, Any]) -> Optional[datetime]:
    if rec.get("event_timestamp") is not None:
        dt = _parse_utc(rec["event_timestamp"])
        if dt is not None:
            return dt
    payload = rec.get("payload") or {}
    for key in ("call_timestamp", "start_timestamp", "transaction_date", "timestamp_iso"):
        if payload.get(key):
            dt = _parse_utc(payload[key])
            if dt is not None:
                return dt
    return None


# ==============================================================================
# 1. Number Profile
# ==============================================================================


def compute_number_profile(
    *,
    case_id: str,
    phone_number: str,
    records: Iterable[Dict[str, Any]],
    start_time: Optional[datetime] = None,
    end_time: Optional[datetime] = None,
    include_samples: int = 20,
) -> Dict[str, Any]:
    norm_target = normalize_phone_number(phone_number)
    target_digits = phone_digits(phone_number)

    total_calls = 0
    incoming = 0
    outgoing = 0
    missed = 0
    other = 0
    total_dur = 0
    max_dur = 0
    contacts: Set[str] = set()
    imeis: Set[str] = set()
    imsis: Set[str] = set()
    towers: Dict[str, Dict[str, Any]] = {}
    caf_profiles: List[Dict[str, Any]] = []
    wa_mentions = 0
    first_seen: Optional[datetime] = None
    last_seen: Optional[datetime] = None
    sample_records: List[Dict[str, Any]] = []
    source_refs: List[Dict[str, Any]] = []
    seen_ref_keys: Set[Tuple[Any, ...]] = set()

    def _track_ref(rec: Dict[str, Any]) -> None:
        ref = _source_ref(rec)
        key = (
            ref["evidence_record_id"],
            ref["record_type"],
            ref["source_sheet"],
            ref["source_page"],
            ref["source_row"],
        )
        if key not in seen_ref_keys:
            seen_ref_keys.add(key)
            source_refs.append(ref)

    def _track_ts(dt: Optional[datetime]) -> None:
        nonlocal first_seen, last_seen
        if dt is None:
            return
        if first_seen is None or dt < first_seen:
            first_seen = dt
        if last_seen is None or dt > last_seen:
            last_seen = dt

    for rec in records:
        rtype = rec.get("record_type")
        payload = rec.get("payload") or {}
        ts = _record_event_ts(rec)

        if rtype == "cdr_record":
            if not _in_range(ts, start_time, end_time):
                continue
            calling = payload.get("calling_number")
            called = payload.get("called_number")
            is_calling = phones_match(calling, phone_number)
            is_called = phones_match(called, phone_number)
            if not (is_calling or is_called):
                continue

            total_calls += 1
            _track_ts(ts)
            _track_ref(rec)

            ctype = str(payload.get("call_type") or "").strip().lower()
            if ctype == "incoming":
                incoming += 1
            elif ctype == "outgoing":
                outgoing += 1
            elif ctype == "missed":
                missed += 1
            else:
                other += 1

            dur = int(payload.get("call_duration_seconds") or 0)
            total_dur += dur
            if dur > max_dur:
                max_dur = dur

            counterparty = called if is_calling else calling
            if counterparty:
                contacts.add(str(counterparty))
            if payload.get("imei"):
                imeis.add(str(payload["imei"]))
            if payload.get("imsi"):
                imsis.add(str(payload["imsi"]))
            tid = payload.get("cell_tower_id")
            if tid:
                t_entry = towers.setdefault(
                    str(tid),
                    {
                        "cell_tower_id": str(tid),
                        "latitude": payload.get("cell_tower_latitude"),
                        "longitude": payload.get("cell_tower_longitude"),
                        "call_count": 0,
                    },
                )
                t_entry["call_count"] += 1

            if len(sample_records) < include_samples:
                sample_records.append(
                    {
                        "call_timestamp": ts.isoformat() if ts else payload.get("call_timestamp"),
                        "calling_number": calling,
                        "called_number": called,
                        "call_type": payload.get("call_type"),
                        "call_duration_seconds": dur,
                        "cell_tower_id": tid,
                        "source_ref": _source_ref(rec),
                    }
                )

        elif rtype == "caf_record":
            conn = payload.get("connection_information") or {}
            sub = payload.get("subscriber_information") or {}
            allotted = conn.get("allotted_mobile_number")
            alt = sub.get("alternate_contact")
            if phones_match(allotted, phone_number) or phones_match(alt, phone_number):
                _track_ref(rec)
                if conn.get("imsi"):
                    imsis.add(str(conn["imsi"]))
                caf_profiles.append(
                    {
                        "caf_number": (payload.get("application_details") or {}).get("caf_number"),
                        "subscriber_name": sub.get("subscriber_name"),
                        "allotted_mobile_number": allotted,
                        "imsi": conn.get("imsi"),
                        "service_provider": (payload.get("application_details") or {}).get("service_provider"),
                        "activation_date": conn.get("activation_date"),
                        "source_ref": _source_ref(rec),
                    }
                )

        elif rtype == "whatsapp_message":
            if not _in_range(ts, start_time, end_time):
                continue
            sender = payload.get("sender") or ""
            msg = payload.get("message") or ""
            sender_hit = phones_match(sender, phone_number)
            body_hit = bool(target_digits and len(target_digits) >= 10 and target_digits[-10:] in phone_digits(msg))
            if sender_hit or body_hit:
                wa_mentions += 1
                _track_ts(ts)
                _track_ref(rec)

    avg_dur = round(total_dur / total_calls, 2) if total_calls > 0 else 0.0
    tower_list = sorted(towers.values(), key=lambda x: (-x["call_count"], x["cell_tower_id"]))

    return {
        "case_id": case_id,
        "phone_number": phone_number,
        "normalized_number": norm_target,
        "total_calls": total_calls,
        "incoming_calls": incoming,
        "outgoing_calls": outgoing,
        "missed_calls": missed,
        "other_calls": other,
        "total_duration_seconds": total_dur,
        "average_duration_seconds": avg_dur,
        "max_duration_seconds": max_dur,
        "unique_contacts_count": len(contacts),
        "first_seen": first_seen.isoformat() if first_seen else None,
        "last_seen": last_seen.isoformat() if last_seen else None,
        "imeis": sorted(imeis),
        "imsis": sorted(imsis),
        "cell_towers": tower_list,
        "caf_profiles": caf_profiles,
        "whatsapp_mentions_count": wa_mentions,
        "sample_records": sample_records,
        "source_refs": source_refs[:200],
    }


# ==============================================================================
# 2. Top Contacts
# ==============================================================================


def compute_top_contacts(
    *,
    case_id: str,
    records: Iterable[Dict[str, Any]],
    phone_number: Optional[str] = None,
    limit: int = 10,
    rank_by: str = "call_count",
    start_time: Optional[datetime] = None,
    end_time: Optional[datetime] = None,
) -> Dict[str, Any]:
    stats: Dict[str, Dict[str, Any]] = {}
    total_calls = 0

    def _entry(num: str) -> Dict[str, Any]:
        return stats.setdefault(
            num,
            {
                "contact_number": num,
                "call_count": 0,
                "incoming_count": 0,
                "outgoing_count": 0,
                "missed_count": 0,
                "total_duration_seconds": 0,
                "first_contact": None,
                "last_contact": None,
                "towers": set(),
                "sample_source_refs": [],
            },
        )

    for rec in records:
        if rec.get("record_type") != "cdr_record":
            continue
        ts = _record_event_ts(rec)
        if not _in_range(ts, start_time, end_time):
            continue
        payload = rec.get("payload") or {}
        calling = str(payload.get("calling_number") or "").strip()
        called = str(payload.get("called_number") or "").strip()
        if not calling and not called:
            continue

        dur = int(payload.get("call_duration_seconds") or 0)
        ctype = str(payload.get("call_type") or "").strip().lower()
        tower = payload.get("cell_tower_id")
        ref = _source_ref(rec)

        targets: List[Tuple[str, str]] = []
        if phone_number:
            if phones_match(calling, phone_number) and called:
                targets.append((called, "outgoing" if not ctype else ctype))
            elif phones_match(called, phone_number) and calling:
                targets.append((calling, "incoming" if not ctype else ctype))
            else:
                continue
        else:
            if calling:
                targets.append((calling, "outgoing" if ctype == "outgoing" else ctype))
            if called and called != calling:
                targets.append((called, "incoming" if ctype == "incoming" else ctype))

        total_calls += 1
        for num, effective_type in targets:
            e = _entry(num)
            e["call_count"] += 1
            if effective_type == "incoming":
                e["incoming_count"] += 1
            elif effective_type == "outgoing":
                e["outgoing_count"] += 1
            elif effective_type == "missed":
                e["missed_count"] += 1
            e["total_duration_seconds"] += dur
            if ts is not None:
                if e["first_contact"] is None or ts < e["first_contact"]:
                    e["first_contact"] = ts
                if e["last_contact"] is None or ts > e["last_contact"]:
                    e["last_contact"] = ts
            if tower:
                e["towers"].add(str(tower))
            if len(e["sample_source_refs"]) < 5:
                e["sample_source_refs"].append(ref)

    key_fn = (
        (lambda x: (-x["total_duration_seconds"], -x["call_count"], x["contact_number"]))
        if rank_by == "total_duration_seconds"
        else (lambda x: (-x["call_count"], -x["total_duration_seconds"], x["contact_number"]))
    )
    ranked = sorted(stats.values(), key=key_fn)[:limit]

    contacts_out = [
        {
            "contact_number": e["contact_number"],
            "call_count": e["call_count"],
            "incoming_count": e["incoming_count"],
            "outgoing_count": e["outgoing_count"],
            "missed_count": e["missed_count"],
            "total_duration_seconds": e["total_duration_seconds"],
            "first_contact": e["first_contact"].isoformat() if e["first_contact"] else None,
            "last_contact": e["last_contact"].isoformat() if e["last_contact"] else None,
            "shared_towers": sorted(e["towers"]),
            "sample_source_refs": e["sample_source_refs"],
        }
        for e in ranked
    ]

    return {
        "case_id": case_id,
        "focus_number": phone_number,
        "rank_by": rank_by,
        "total_calls_analyzed": total_calls,
        "contacts": contacts_out,
    }


# ==============================================================================
# 3. Time Window
# ==============================================================================


def _summarize_event(rtype: str, payload: Dict[str, Any]) -> str:
    if rtype == "cdr_record":
        return (
            f"Call {payload.get('calling_number')} -> {payload.get('called_number')} "
            f"({payload.get('call_duration_seconds', 0)}s, {payload.get('call_type') or 'unknown'})"
        )
    if rtype == "ipdr_record":
        return (
            f"IPDR {payload.get('source_ip')}:{payload.get('source_port')} -> "
            f"{payload.get('destination_ip')}:{payload.get('destination_port')} ({payload.get('protocol')})"
        )
    if rtype == "bank_transaction":
        amt = f"debit={payload.get('debit')}" if payload.get("debit") else f"credit={payload.get('credit')}"
        return f"Bank txn ({amt}) {payload.get('description') or ''}".strip()
    if rtype == "whatsapp_message":
        sender = payload.get("sender") or "system"
        text = str(payload.get("message") or "")[:100]
        return f"WhatsApp [{sender}]: {text}"
    return rtype


def compute_time_window(
    *,
    case_id: str,
    records: Iterable[Dict[str, Any]],
    start_time: datetime,
    end_time: datetime,
    record_types: Optional[List[str]] = None,
    phone_number: Optional[str] = None,
    ip_address: Optional[str] = None,
    account_number: Optional[str] = None,
    cell_tower_id: Optional[str] = None,
    limit: int = 200,
    offset: int = 0,
) -> Dict[str, Any]:
    allowed_types = set(record_types) if record_types else None
    matched: List[Tuple[datetime, Dict[str, Any]]] = []
    counts_by_type: Counter[str] = Counter()

    for rec in records:
        rtype = str(rec.get("record_type") or "")
        if allowed_types and rtype not in allowed_types:
            continue
        ts = _record_event_ts(rec)
        if not _in_range(ts, start_time, end_time) or ts is None:
            continue
        payload = rec.get("payload") or {}

        if phone_number:
            if rtype == "cdr_record":
                if not (
                    phones_match(payload.get("calling_number"), phone_number)
                    or phones_match(payload.get("called_number"), phone_number)
                ):
                    continue
            elif rtype == "whatsapp_message":
                if not phones_match(payload.get("sender"), phone_number):
                    continue
            else:
                continue

        if ip_address:
            if rtype != "ipdr_record":
                continue
            if payload.get("source_ip") != ip_address and payload.get("destination_ip") != ip_address:
                continue

        if account_number:
            if rtype != "bank_transaction":
                continue
            if str(payload.get("account_number") or "") != account_number:
                continue

        if cell_tower_id:
            if rtype != "cdr_record":
                continue
            if str(payload.get("cell_tower_id") or "") != cell_tower_id:
                continue

        counts_by_type[rtype] += 1
        matched.append(
            (
                ts,
                {
                    "event_timestamp": ts.isoformat(),
                    "record_type": rtype,
                    "summary": _summarize_event(rtype, payload),
                    "data": payload,
                    "source_ref": _source_ref(rec),
                },
            )
        )

    matched.sort(key=lambda item: item[0])
    page = [item[1] for item in matched[offset : offset + limit]]

    return {
        "case_id": case_id,
        "start_time": start_time.isoformat(),
        "end_time": end_time.isoformat(),
        "total_events": len(matched),
        "counts_by_type": dict(counts_by_type),
        "events": page,
    }


# ==============================================================================
# 4. Call-Bank Temporal Match
# ==============================================================================


def compute_call_bank_match(
    *,
    case_id: str,
    records: Iterable[Dict[str, Any]],
    window_minutes: int = 30,
    direction: str = "both",
    phone_number: Optional[str] = None,
    account_number: Optional[str] = None,
    min_amount: Optional[float] = None,
    txn_type: str = "both",
    limit: int = 100,
) -> Dict[str, Any]:
    calls: List[Tuple[datetime, Dict[str, Any]]] = []
    txns: List[Tuple[datetime, Dict[str, Any]]] = []

    for rec in records:
        rtype = rec.get("record_type")
        ts = _record_event_ts(rec)
        if ts is None:
            continue
        payload = rec.get("payload") or {}

        if rtype == "cdr_record":
            if phone_number and not (
                phones_match(payload.get("calling_number"), phone_number)
                or phones_match(payload.get("called_number"), phone_number)
            ):
                continue
            calls.append((ts, rec))
        elif rtype == "bank_transaction":
            if account_number and str(payload.get("account_number") or "") != account_number:
                continue
            deb = payload.get("debit")
            cre = payload.get("credit")
            if txn_type == "debit" and (deb is None or deb <= 0):
                continue
            if txn_type == "credit" and (cre is None or cre <= 0):
                continue
            if min_amount is not None:
                amt = max(float(deb or 0.0), float(cre or 0.0))
                if amt < min_amount:
                    continue
            txns.append((ts, rec))

    window_seconds = window_minutes * 60
    matches: List[Dict[str, Any]] = []

    for call_ts, call_rec in calls:
        c_pay = call_rec.get("payload") or {}
        for txn_ts, txn_rec in txns:
            delta = (txn_ts - call_ts).total_seconds()  # positive => call before txn
            if abs(delta) > window_seconds:
                continue
            if delta > 0:
                rel = "call_before_txn"
            elif delta < 0:
                rel = "call_after_txn"
            else:
                rel = "simultaneous"

            if direction == "call_before_txn" and delta < 0:
                continue
            if direction == "call_after_txn" and delta > 0:
                continue

            b_pay = txn_rec.get("payload") or {}
            matches.append(
                {
                    "delta_seconds": round(delta, 2),
                    "relation": rel,
                    "call_timestamp": call_ts.isoformat(),
                    "transaction_timestamp": txn_ts.isoformat(),
                    "calling_number": c_pay.get("calling_number"),
                    "called_number": c_pay.get("called_number"),
                    "call_duration_seconds": c_pay.get("call_duration_seconds"),
                    "account_number": b_pay.get("account_number"),
                    "debit": b_pay.get("debit"),
                    "credit": b_pay.get("credit"),
                    "utr": b_pay.get("transaction_id_or_utr"),
                    "description": b_pay.get("description"),
                    "call_source_ref": _source_ref(call_rec),
                    "bank_source_ref": _source_ref(txn_rec),
                }
            )

    matches.sort(key=lambda m: (abs(m["delta_seconds"]), m["call_timestamp"]))
    return {
        "case_id": case_id,
        "window_minutes": window_minutes,
        "direction": direction,
        "total_calls_checked": len(calls),
        "total_transactions_checked": len(txns),
        "total_matches": len(matches),
        "note": "Temporal correlation indicates proximity in time only and does not imply causation or wrongdoing.",
        "matches": matches[:limit],
    }


# ==============================================================================
# 5. Cross-Case Links (Strictly Scoped to Authorized Cases Only)
# ==============================================================================


def _extract_indicators(rec: Dict[str, Any]) -> List[Tuple[str, str]]:
    rtype = rec.get("record_type")
    payload = rec.get("payload") or {}
    found: List[Tuple[str, str]] = []

    if rtype == "cdr_record":
        for key in ("calling_number", "called_number"):
            norm = normalize_phone_number(payload.get(key))
            if norm:
                found.append(("phone_number", norm))
        if payload.get("imei"):
            found.append(("imei", str(payload["imei"]).strip()))
        if payload.get("imsi"):
            found.append(("imsi", str(payload["imsi"]).strip()))
    elif rtype == "ipdr_record":
        for key in ("source_ip", "destination_ip"):
            val = str(payload.get(key) or "").strip()
            if val:
                found.append(("ip_address", val))
    elif rtype == "bank_transaction":
        acct = str(payload.get("account_number") or "").strip()
        if acct:
            found.append(("account_number", acct))
        for key in ("transaction_id_or_utr", "utr_from_description"):
            val = str(payload.get(key) or "").strip()
            if val:
                found.append(("utr", val))
    elif rtype == "caf_record":
        conn = payload.get("connection_information") or {}
        sub = payload.get("subscriber_information") or {}
        for phone in (conn.get("allotted_mobile_number"), sub.get("alternate_contact")):
            norm = normalize_phone_number(phone)
            if norm:
                found.append(("phone_number", norm))
        if conn.get("imsi"):
            found.append(("imsi", str(conn["imsi"]).strip()))
        if sub.get("email"):
            found.append(("email", str(sub["email"]).strip().lower()))

    return found


def compute_cross_case_links(
    *,
    source_case_id: str,
    source_records: Iterable[Dict[str, Any]],
    authorized_other_cases: Dict[str, Tuple[Optional[str], Iterable[Dict[str, Any]]]],
) -> Dict[str, Any]:
    """Identify shared indicators between `source_case_id` and authorized sibling cases only."""
    src_index: Dict[Tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
    for rec in source_records:
        ref = _source_ref(rec)
        for ind_type, ind_val in _extract_indicators(rec):
            src_index[(ind_type, ind_val)].append(ref)

    links: List[Dict[str, Any]] = []
    links_by_type: Counter[str] = Counter()

    for other_case_id, (crime_no, other_records) in authorized_other_cases.items():
        if other_case_id == source_case_id:
            continue
        other_index: Dict[Tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
        for rec in other_records:
            ref = _source_ref(rec)
            for ind_type, ind_val in _extract_indicators(rec):
                if (ind_type, ind_val) in src_index:
                    other_index[(ind_type, ind_val)].append(ref)

        for (ind_type, ind_val), other_refs in sorted(other_index.items()):
            src_refs = src_index[(ind_type, ind_val)]
            links_by_type[ind_type] += 1
            links.append(
                {
                    "indicator_type": ind_type,
                    "indicator_value": ind_val,
                    "linked_case_id": other_case_id,
                    "linked_crime_number": crime_no,
                    "source_occurrences": len(src_refs),
                    "linked_occurrences": len(other_refs),
                    "source_refs": src_refs[:10],
                    "linked_refs": other_refs[:10],
                }
            )

    links.sort(key=lambda x: (x["indicator_type"], x["indicator_value"], x["linked_case_id"]))
    return {
        "case_id": source_case_id,
        "authorized_cases_checked": len(authorized_other_cases),
        "total_links": len(links),
        "note": (
            "Shared identifiers indicate investigative leads requiring officer validation "
            "and do not establish a connection between individuals or cases."
        ),
        "links_by_type": dict(links_by_type),
        "links": links,
    }
