"""Customer Application Form (CAF) PDF parser (digital text + RapidOCR scanned fallback)."""

import re
from typing import Any, Dict, List, Optional, Tuple

import pymupdf

from app.evidence.config import PARSER_VERSIONS
from app.evidence.ocr import ocr_pdf_page
from app.evidence.parsers.base import ParseResult

LABEL_MAP: Dict[str, Tuple[str, str]] = {
    "cafnumber": ("application_details", "caf_number"),
    "uniquecustomerapplicationformcafno": ("application_details", "caf_number"),
    "applicationdate": ("application_details", "application_date"),
    "connectiontype": ("application_details", "connection_type"),
    "typeofconnection": ("application_details", "connection_type"),
    "serviceprovider": ("application_details", "service_provider"),
    "telecomcircle": ("application_details", "circle"),
    "subscribername": ("subscriber_information", "subscriber_name"),
    "nameofthesubscriber": ("subscriber_information", "subscriber_name"),
    "fatherspousename": ("subscriber_information", "father_or_spouse_name"),
    "dateofbirth": ("subscriber_information", "date_of_birth"),
    "gender": ("subscriber_information", "gender"),
    "nationality": ("subscriber_information", "nationality"),
    "profession": ("subscriber_information", "profession"),
    "emailaddress": ("subscriber_information", "email"),
    "alternatecontact": ("subscriber_information", "alternate_contact"),
    "localhousebuilding": ("address_local", "house_no"),
    "localstreet": ("address_local", "street"),
    "locallocality": ("address_local", "locality"),
    "localcitydistrict": ("address_local", "city_district"),
    "localstatepin": ("address_local", "state_pin"),
    "permanenthousestreet": ("address_permanent", "house_street"),
    "permanentlocality": ("address_permanent", "locality"),
    "permanentcitydistrictstatepin": ("address_permanent", "city_district_state_pin"),
    "allottedmobilenumber": ("connection_information", "allotted_mobile_number"),
    "mobilenumberallotted": ("connection_information", "allotted_mobile_number"),
    "imsinumber": ("connection_information", "imsi"),
    "imsino": ("connection_information", "imsi"),
    "simserialnumber": ("connection_information", "sim_serial_number"),
    "tariffplan": ("connection_information", "tariff_plan"),
    "activationdate": ("connection_information", "activation_date"),
    "connectionstatus": ("connection_information", "connection_status"),
    "poidocumenttype": ("verification_fields", "poi_document_type"),
    "poidocumentnumber": ("verification_fields", "poi_document_number"),
    "poiissuingauthority": ("verification_fields", "poi_issuing_authority"),
    "poadocumenttype": ("verification_fields", "poa_document_type"),
    "poadocumentnumber": ("verification_fields", "poa_document_number"),
    "pointofsaleposcode": ("verification_fields", "pos_code"),
    "pointofsaleposname": ("verification_fields", "pos_name"),
    "customerotpverified": ("verification_fields", "customer_otp_verified"),
    "customerotptimestamp": ("verification_fields", "customer_otp_timestamp"),
    "activationofficername": ("verification_fields", "ao_name"),
    "activationofficercode": ("verification_fields", "ao_code"),
    "aodigitalsigntimestamp": ("verification_fields", "ao_digital_signature_timestamp"),
}


def _norm_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _extract_digital_kv(page: pymupdf.Page) -> List[Tuple[str, str]]:
    words = page.get_text("words")
    if not words:
        return []
    rows: Dict[int, List[Tuple[float, str]]] = {}
    for w in words:
        x0, y0, txt = float(w[0]), float(w[1]), str(w[4])
        yb = int(round(y0 / 4.0))
        rows.setdefault(yb, []).append((x0, txt))

    pairs: List[Tuple[str, str]] = []
    for yb in sorted(rows.keys()):
        items = sorted(rows[yb], key=lambda t: t[0])
        left = " ".join(t[1] for t in items if t[0] < 220).strip()
        right = " ".join(t[1] for t in items if t[0] >= 220).strip()
        if left and right and ":" in left:
            pairs.append((left.rstrip(":"), right))
    return pairs


def _extract_ocr_kv(page: pymupdf.Page, dpi: int = 180) -> Tuple[List[Tuple[str, str]], str]:
    ocr_lines = ocr_pdf_page(page, dpi=dpi)
    raw_text = "\n".join(ln.text for ln in ocr_lines)
    if not ocr_lines:
        return [], raw_text

    max_x = max(ln.x2 for ln in ocr_lines)
    split_x = max_x * 0.40

    used = [False] * len(ocr_lines)
    pairs: List[Tuple[str, str]] = []
    for i, ln in enumerate(ocr_lines):
        if used[i]:
            continue
        if ln.x < split_x and ":" in ln.text:
            best_j = None
            best_dy = 22.0
            for j, cand in enumerate(ocr_lines):
                if j == i or used[j] or cand.x < split_x:
                    continue
                dy = abs(cand.y - ln.y)
                if dy < best_dy:
                    best_dy = dy
                    best_j = j
            if best_j is not None:
                used[i] = True
                used[best_j] = True
                pairs.append((ln.text.rstrip(":"), ocr_lines[best_j].text.strip()))
    return pairs, raw_text


def _assemble_structured_caf(
    kv_pairs_with_page: List[Tuple[str, str, int]]
) -> Tuple[Dict[str, Any], Dict[str, int]]:
    out: Dict[str, Any] = {
        "application_details": {
            "caf_number": None,
            "application_date": None,
            "connection_type": None,
            "service_provider": None,
            "circle": None,
        },
        "subscriber_information": {
            "subscriber_name": None,
            "father_or_spouse_name": None,
            "date_of_birth": None,
            "gender": None,
            "nationality": None,
            "profession": None,
            "email": None,
            "alternate_contact": None,
        },
        "address": {
            "local_address": {
                "house_no": None,
                "street": None,
                "locality": None,
                "city": None,
                "district": None,
                "state": None,
                "pin_code": None,
            },
            "permanent_address": {
                "house_no": None,
                "street": None,
                "locality": None,
                "city": None,
                "district": None,
                "state": None,
                "pin_code": None,
            },
        },
        "connection_information": {
            "allotted_mobile_number": None,
            "imsi": None,
            "sim_serial_number": None,
            "tariff_plan": None,
            "activation_date": None,
            "connection_status": None,
        },
        "verification_fields": {
            "poi_document_type": None,
            "poi_document_number": None,
            "poi_issuing_authority": None,
            "poa_document_type": None,
            "poa_document_number": None,
            "pos_code": None,
            "pos_name": None,
            "customer_otp_verified": None,
            "customer_otp_timestamp": None,
            "ao_name": None,
            "ao_code": None,
            "ao_digital_signature_timestamp": None,
        },
    }
    field_sources: Dict[str, int] = {}

    for raw_k, raw_v, page_num in kv_pairs_with_page:
        nk = _norm_key(raw_k)
        target = LABEL_MAP.get(nk)
        if not target:
            continue
        sec, field = target
        val: Any = raw_v.strip()
        if field == "customer_otp_verified":
            val = val.lower() == "true"

        if sec == "address_local":
            if field == "city_district" and "," in val:
                c, d = [x.strip() for x in val.split(",", 1)]
                out["address"]["local_address"]["city"] = c
                out["address"]["local_address"]["district"] = d
                field_sources["address.local_address.city"] = page_num
                field_sources["address.local_address.district"] = page_num
            elif field == "state_pin" and "-" in val:
                s, p = [x.strip() for x in val.rsplit("-", 1)]
                out["address"]["local_address"]["state"] = s
                out["address"]["local_address"]["pin_code"] = p
                field_sources["address.local_address.state"] = page_num
                field_sources["address.local_address.pin_code"] = page_num
            else:
                out["address"]["local_address"][field] = val
                field_sources[f"address.local_address.{field}"] = page_num
        elif sec == "address_permanent":
            if field == "house_street" and "," in val:
                parts = [x.strip() for x in val.split(",")]
                out["address"]["permanent_address"]["house_no"] = ", ".join(parts[:-1]) if len(parts) > 2 else parts[0]
                out["address"]["permanent_address"]["street"] = parts[-1]
                field_sources["address.permanent_address.house_no"] = page_num
                field_sources["address.permanent_address.street"] = page_num
            elif field == "city_district_state_pin":
                left_part, pin_part = (val.rsplit("-", 1) + [""])[:2] if "-" in val else (val, "")
                tokens = [t.strip() for t in left_part.split(",") if t.strip()]
                if len(tokens) >= 3:
                    out["address"]["permanent_address"]["city"] = tokens[0]
                    out["address"]["permanent_address"]["district"] = tokens[1]
                    out["address"]["permanent_address"]["state"] = tokens[2]
                    field_sources["address.permanent_address.city"] = page_num
                    field_sources["address.permanent_address.district"] = page_num
                    field_sources["address.permanent_address.state"] = page_num
                if pin_part.strip():
                    out["address"]["permanent_address"]["pin_code"] = pin_part.strip()
                    field_sources["address.permanent_address.pin_code"] = page_num
            else:
                out["address"]["permanent_address"][field] = val
                field_sources[f"address.permanent_address.{field}"] = page_num
        else:
            out[sec][field] = val
            field_sources[f"{sec}.{field}"] = page_num

    return out, field_sources


def parse_caf(filename: str, data: bytes) -> ParseResult:
    """Parse digital or scanned CAF PDF into structured JSON with page-level traceability."""
    parser_name = "caf_parser"
    version = PARSER_VERSIONS[parser_name]
    warnings: List[str] = []
    errors: List[str] = []

    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:
        return ParseResult(
            parser_name=parser_name,
            parser_version=version,
            processing_status="failed",
            extracted_record_count=0,
            extracted_data=None,
            errors=[f"Failed to open CAF PDF: {exc}"],
        )

    try:
        page_count = len(doc)
        if page_count == 0:
            return ParseResult(
                parser_name=parser_name,
                parser_version=version,
                processing_status="failed",
                extracted_record_count=0,
                extracted_data=None,
                errors=["CAF PDF contains 0 pages"],
            )

        all_kv: List[Tuple[str, str, int]] = []
        raw_pages: List[str] = []
        ocr_pages: List[int] = []

        for idx, page in enumerate(doc):
            page_num = idx + 1
            txt = page.get_text().strip()
            if len(txt) >= 40:
                raw_pages.append(txt)
                for k, v in _extract_digital_kv(page):
                    all_kv.append((k, v, page_num))
            else:
                kv, ocr_txt = _extract_ocr_kv(page, dpi=180)
                raw_pages.append(ocr_txt)
                for k, v in kv:
                    all_kv.append((k, v, page_num))
                ocr_pages.append(page_num)

        full_text = "\n".join(raw_pages)
        is_blank_spec = (
            "annexure-i" in full_text.lower()
            and "mandatory fields" in full_text.lower()
            and ("____" in full_text or "---" in full_text)
        )
        if is_blank_spec:
            warnings.append("Document appears to be a blank CAF regulatory specification/template, not a filled subscriber CAF")
            return ParseResult(
                parser_name=parser_name,
                parser_version=version,
                processing_status="unsupported",
                extracted_record_count=0,
                extracted_data={
                    "form_status": "blank_template_or_specification",
                    "page_count": page_count,
                    "ocr_used": bool(ocr_pages),
                    "raw_text_preview": full_text[:1500],
                },
                warnings=warnings,
                errors=["Blank CAF specification/template has no populated subscriber values to extract"],
            )

        structured, field_sources = _assemble_structured_caf(all_kv)
        if ocr_pages:
            warnings.append(f"OCR fallback applied to scanned CAF page(s): {ocr_pages}")

        is_synthetic = (
            "SYNTHETIC TEST DATA" in re.sub(r"\s+", " ", full_text).upper()
            or "SYNTHETICTESTDATA" in full_text.upper()
        )
        populated = sum(
            1
            for sec in (
                structured["application_details"],
                structured["subscriber_information"],
                structured["connection_information"],
                structured["verification_fields"],
            )
            for v in sec.values()
            if v is not None
        )

        if populated == 0:
            return ParseResult(
                parser_name=parser_name,
                parser_version=version,
                processing_status="unsupported",
                extracted_record_count=0,
                extracted_data={
                    "page_count": page_count,
                    "ocr_used": bool(ocr_pages),
                    "raw_text_preview": full_text[:1500],
                },
                warnings=warnings,
                errors=["CAF layout not recognized or no key-value fields could be extracted"],
            )

        required_present = all(
            structured[s][f] is not None
            for s, f in [
                ("application_details", "caf_number"),
                ("subscriber_information", "subscriber_name"),
                ("connection_information", "allotted_mobile_number"),
            ]
        )
        status = "success" if required_present else "partial"
        if not required_present:
            warnings.append("One or more core CAF fields (caf_number, subscriber_name, allotted_mobile_number) could not be extracted")

        page_numbers = sorted(set(field_sources.values())) if field_sources else [1]
        return ParseResult(
            parser_name=parser_name,
            parser_version=version,
            processing_status=status,
            extracted_record_count=1,
            extracted_data={
                "page_count": page_count,
                "ocr_used": bool(ocr_pages),
                "ocr_pages": ocr_pages,
                "source_pages": page_numbers,
                "field_sources": field_sources,
                "synthetic_banner_detected": is_synthetic,
                "populated_core_field_count": populated,
                "caf_record": structured,
            },
            warnings=warnings,
            errors=errors,
        )
    finally:
        doc.close()
