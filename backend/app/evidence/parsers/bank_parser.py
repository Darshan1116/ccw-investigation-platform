"""Bank statement parser supporting CSV (with configurable mapping) and Type 1/2 digital & scanned Indian bank PDFs."""

import csv
import io
import re
from typing import Any, Dict, List, Optional, Tuple

import pymupdf

from app.evidence.column_mapping import resolve_column_mapping
from app.evidence.config import PARSER_VERSIONS
from app.evidence.ocr import ocr_image_bytes
from app.evidence.parsers.base import ParseResult, parse_timestamp_flexible

UTR_PATTERNS = [
    re.compile(r"NEFT\s*(?:Cr|Dr)?-([A-Za-z0-9]{8,22})", re.IGNORECASE),
    re.compile(r"RTGS\s*(?:Cr|Dr)?-([A-Za-z0-9]{10,24})", re.IGNORECASE),
    re.compile(r"IMPS\s*(?:Cr|Dr)?-([0-9]{8,18})", re.IGNORECASE),
    re.compile(r"UPI/(?:CR|DR)/([0-9]{8,18})", re.IGNORECASE),
]

DATE_DMY_DASH_RE = re.compile(r"^\d{2}-\d{2}-\d{4}$")
DATE_DMY_SLASH_RE = re.compile(r"^\d{2}/\d{2}/\d{4}$")
TXN_ID_RE = re.compile(r"^S\d{6,}$")


def _extract_utr(description: str) -> Optional[str]:
    if not description:
        return None
    for pat in UTR_PATTERNS:
        m = pat.search(description)
        if m:
            return m.group(1)
    return None


def _parse_amount(text: str) -> Optional[float]:
    if not text:
        return None
    cleaned = text.replace("Rs.", "").replace("Rs", "").replace("₹", "").replace(",", "").strip()
    if not cleaned or cleaned in ("-", "--", "N/A"):
        return None
    m = re.search(r"-?\d+(?:\.\d+)?", cleaned)
    if not m:
        return None
    return float(m.group(0))


def _parse_bank_csv(
    data: bytes,
    column_mapping: Optional[Dict[str, Any]] = None,
) -> ParseResult:
    parser_name = "bank_parser"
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
        return ParseResult(parser_name, version, "failed", 0, None, errors=["Bank CSV has no header row"])

    resolved, missing_required, unmapped_cols = resolve_column_mapping(
        "bank_statement_csv", list(reader.fieldnames), custom_mapping=column_mapping
    )
    c_date = resolved.get("transaction_date")
    c_desc = resolved.get("description")
    c_deb = resolved.get("debit")
    c_cre = resolved.get("credit")
    c_amt = resolved.get("amount")
    c_crdr = resolved.get("cr_dr")
    c_bal = resolved.get("balance")
    c_utr = resolved.get("transaction_id_or_utr")
    c_acct = resolved.get("account_number")

    if missing_required:
        return ParseResult(
            parser_name,
            version,
            "unsupported",
            0,
            {
                "detected_columns": list(reader.fieldnames),
                "resolved_column_mapping": resolved,
            },
            errors=[
                f"Unsupported bank CSV layout: missing required column(s): {', '.join(missing_required)}"
            ],
        )

    txs: List[Dict[str, Any]] = []
    invalid = 0
    for idx, row in enumerate(reader, start=1):
        row_errors: List[str] = []
        d_raw = (row.get(c_date) or "").strip()  # type: ignore[arg-type]
        dt = parse_timestamp_flexible(d_raw)
        desc = (row.get(c_desc) or "").strip()  # type: ignore[arg-type]
        deb = _parse_amount(row.get(c_deb, "")) if c_deb else None
        cre = _parse_amount(row.get(c_cre, "")) if c_cre else None
        if deb is None and cre is None and c_amt:
            amt = _parse_amount(row.get(c_amt, ""))
            crdr = (row.get(c_crdr) or "").strip().upper() if c_crdr else ""
            if amt is not None:
                if crdr in ("DR", "DEBIT"):
                    deb = abs(amt)
                elif crdr in ("CR", "CREDIT"):
                    cre = abs(amt)
                elif amt < 0:
                    deb = abs(amt)
                else:
                    cre = amt
        bal = _parse_amount(row.get(c_bal, "")) if c_bal else None
        utr = ((row.get(c_utr) or "").strip() or None) if c_utr else _extract_utr(desc)

        if dt is None:
            row_errors.append(f"invalid transaction_date '{d_raw}'")
        if deb is None and cre is None:
            row_errors.append("missing debit and credit amount")

        if row_errors:
            invalid += 1
            errors.append(f"Row {idx}: {'; '.join(row_errors)}")

        txs.append(
            {
                "row_number": idx,
                "source_line_number": idx + 1,
                "transaction_date": dt.isoformat() if dt else d_raw or None,
                "description": desc or None,
                "transaction_id_or_utr": utr,
                "debit": deb,
                "credit": cre,
                "balance": bal,
                "account_number": ((row.get(c_acct) or "").strip() or None) if c_acct else None,
                "is_valid": len(row_errors) == 0,
                "row_errors": row_errors,
            }
        )

    if not txs:
        return ParseResult(
            parser_name=parser_name,
            parser_version=version,
            processing_status="failed",
            extracted_record_count=0,
            extracted_data={"layout": "bank_csv", "ocr_used": False, "transactions": []},
            warnings=warnings,
            errors=["Bank CSV contains headers but zero transaction rows"],
        )

    status = "success" if invalid == 0 else ("partial" if invalid < len(txs) else "failed")
    return ParseResult(
        parser_name=parser_name,
        parser_version=version,
        processing_status=status,
        extracted_record_count=len(txs),
        extracted_data={
            "layout": "bank_csv",
            "ocr_used": False,
            "source_columns": list(reader.fieldnames),
            "resolved_column_mapping": resolved,
            "unmapped_columns": unmapped_cols,
            "valid_record_count": len(txs) - invalid,
            "invalid_record_count": invalid,
            "transactions": txs,
        },
        warnings=warnings,
        errors=errors,
    )


def _extract_horizontal_words(page: pymupdf.Page) -> List[Tuple[float, float, float, float, str]]:
    """Extract only horizontal (non-rotated watermark) word boxes from a digital PDF page."""
    d = page.get_text("dict")
    spans: List[Tuple[float, float, float, float, str]] = []
    for block in d.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            ldir = line.get("dir", (1.0, 0.0))
            if abs(ldir[0] - 1.0) > 0.05 or abs(ldir[1]) > 0.05:
                continue
            for sp in line.get("spans", []):
                txt = sp.get("text", "").strip()
                if not txt:
                    continue
                x0, y0, x1, y1 = sp["bbox"]
                spans.append((float(x0), float(y0), float(x1), float(y1), txt))
    return spans


def _extract_header_metadata_from_text(p1_text: str) -> Dict[str, Optional[str]]:
    """Extract common Indian bank statement header fields cleanly without inventing values."""
    lines = [ln.strip() for ln in p1_text.splitlines() if ln.strip()]

    def find_after(labels: List[str]) -> Optional[str]:
        for i, ln in enumerate(lines):
            low = ln.lower()
            for lbl in labels:
                if low == lbl or low.startswith(lbl + ":") or low.replace(" ", "") == lbl.replace(" ", ""):
                    if ":" in ln and ln.split(":", 1)[1].strip():
                        return ln.split(":", 1)[1].strip()
                    if i + 1 < len(lines):
                        return lines[i + 1].strip()
        return None

    bank_name = lines[1] if len(lines) > 1 and lines[0].lower().startswith("page") else (lines[0] if lines else None)
    return {
        "bank_name": bank_name,
        "account_holder": find_after(["account holders name", "account holder"]),
        "customer_id": find_after(["customer id", "customerld"]),
        "account_number": find_after(["account number"]),
        "ifsc_code": find_after(["ifsc code"]),
        "micr_code": find_after(["micr code"]),
        "account_type": find_after(["product name", "account type"]),
        "currency": find_after(["account currency", "currency"]),
        "opening_balance": _parse_amount(find_after(["opening balance"]) or ""),
        "closing_balance": _parse_amount(find_after(["closing balance"]) or ""),
    }


def _parse_digital_type1(doc: pymupdf.Document) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    p1_spans = _extract_horizontal_words(doc[0])
    p1_lines = "\n".join(s[4] for s in sorted(p1_spans, key=lambda x: (round(x[1] / 5), x[0])))
    header = _extract_header_metadata_from_text(p1_lines)

    txs: List[Dict[str, Any]] = []
    for page_idx, page in enumerate(doc, start=1):
        spans = _extract_horizontal_words(page)
        anchors = sorted(
            [s for s in spans if s[0] < 75 and DATE_DMY_DASH_RE.match(s[4])],
            key=lambda s: s[1],
        )
        for idx, anc in enumerate(anchors):
            y_start = anc[1] - 3.0
            y_end = (anchors[idx + 1][1] - 2.0) if idx + 1 < len(anchors) else (anc[1] + 40.0)
            row_spans = [s for s in spans if y_start <= s[1] < y_end]
            row_spans.sort(key=lambda s: (round(s[1] / 4.0), s[0]))

            txn_parts = [s[4] for s in row_spans if s[0] < 75]
            val_parts = [s[4] for s in row_spans if 80 <= s[0] < 128]
            chq_parts = [s[4] for s in row_spans if 128 <= s[0] < 170]
            desc_parts = [s[4] for s in row_spans if 170 <= s[0] < 342]
            branch_parts = [s[4] for s in row_spans if 342 <= s[0] < 385]
            deb_parts = [s[4] for s in row_spans if 385 <= s[0] < 450]
            cre_parts = [s[4] for s in row_spans if 450 <= s[0] < 515]
            bal_parts = [s[4] for s in row_spans if s[0] >= 515]

            desc = " ".join(desc_parts).strip()
            txs.append(
                {
                    "row_number": len(txs) + 1,
                    "page_number": page_idx,
                    "transaction_date": " ".join(txn_parts).strip() or None,
                    "value_date": " ".join(val_parts).strip() or None,
                    "cheque_no": " ".join(chq_parts).strip() or None,
                    "description": desc or None,
                    "transaction_id_or_utr": _extract_utr(desc),
                    "branch_code": " ".join(branch_parts).strip() or None,
                    "debit": _parse_amount(" ".join(deb_parts)),
                    "credit": _parse_amount(" ".join(cre_parts)),
                    "balance": _parse_amount(" ".join(bal_parts)),
                    "account_number": header.get("account_number"),
                }
            )
    return header, txs


def _parse_digital_type2(doc: pymupdf.Document) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    p1_spans = _extract_horizontal_words(doc[0])
    p1_lines = "\n".join(s[4] for s in sorted(p1_spans, key=lambda x: (round(x[1] / 5), x[0])))
    header = _extract_header_metadata_from_text(p1_lines)

    txs: List[Dict[str, Any]] = []
    for page_idx, page in enumerate(doc, start=1):
        spans = _extract_horizontal_words(page)
        anchors = sorted(
            [s for s in spans if 45 <= s[0] < 95 and TXN_ID_RE.match(s[4])],
            key=lambda s: s[1],
        )
        for idx, anc in enumerate(anchors):
            y_start = anc[1] - 9.0
            y_end = (anchors[idx + 1][1] - 9.0) if idx + 1 < len(anchors) else (anc[1] + 20.0)
            row_spans = [s for s in spans if y_start <= s[1] < y_end]
            row_spans.sort(key=lambda s: (round(s[1] / 4.0), s[0]))

            val_parts = [s[4] for s in row_spans if 95 <= s[0] < 142]
            posted_parts = [s[4] for s in row_spans if 142 <= s[0] < 235]
            chq_parts = [s[4] for s in row_spans if 235 <= s[0] < 285]
            desc_parts = [s[4] for s in row_spans if 285 <= s[0] < 430]
            crdr_parts = [s[4] for s in row_spans if 430 <= s[0] < 462]
            amt_parts = [s[4] for s in row_spans if 462 <= s[0] < 518]
            bal_parts = [s[4] for s in row_spans if s[0] >= 518]

            crdr = " ".join(crdr_parts).strip().upper()
            amt = _parse_amount(" ".join(amt_parts))
            deb = amt if crdr == "DR" else None
            cre = amt if crdr == "CR" else None
            desc = " ".join(desc_parts).strip()

            txs.append(
                {
                    "row_number": len(txs) + 1,
                    "page_number": page_idx,
                    "transaction_id_or_utr": anc[4],
                    "utr_from_description": _extract_utr(desc),
                    "transaction_date": " ".join(val_parts).strip() or None,
                    "txn_posted_date": " ".join(posted_parts).strip() or None,
                    "cheque_no": " ".join(chq_parts).strip() or None,
                    "description": desc or None,
                    "cr_dr": crdr or None,
                    "debit": deb,
                    "credit": cre,
                    "balance": _parse_amount(" ".join(bal_parts)),
                    "account_number": header.get("account_number"),
                }
            )
    return header, txs


def _parse_scanned_bank_pdf(doc: pymupdf.Document) -> Tuple[str, Dict[str, Any], List[Dict[str, Any]]]:
    """Run RapidOCR on scanned bank statement pages and parse Type 1 or Type 2 fractional columns."""
    all_page_lines = []
    for page in doc:
        pix = page.get_pixmap(dpi=150)
        lines = ocr_image_bytes(pix.tobytes("png"))
        all_page_lines.append((pix.width, pix.height, lines))

    p1_w, _, p1_lines = all_page_lines[0]
    p1_text = "\n".join(ln.text for ln in p1_lines)
    p1_compact = re.sub(r"\s+", "", p1_text.lower())

    if "cr/dr" in p1_compact or "availablebalance" in p1_compact or "txnposteddate" in p1_compact:
        layout = "scanned_type2"
    elif "debit" in p1_compact and "credit" in p1_compact and "balance" in p1_compact:
        layout = "scanned_type1"
    else:
        return "unsupported", {}, []

    header: Dict[str, Any] = {
        "bank_name": p1_lines[0].text if p1_lines else None,
        "account_holder": None,
        "customer_id": None,
        "account_number": None,
        "ifsc_code": None,
        "micr_code": None,
        "opening_balance": None,
        "closing_balance": None,
    }
    for ln in p1_lines:
        if ln.x / p1_w < 0.30:
            key = re.sub(r"[^a-z]", "", ln.text.lower())
            val_cand = min(
                [c for c in p1_lines if c.x / p1_w >= 0.30 and abs(c.y - ln.y) < 25],
                key=lambda c: abs(c.y - ln.y),
                default=None,
            )
            if val_cand:
                if "accountholder" in key:
                    header["account_holder"] = val_cand.text
                elif "customer" in key:
                    header["customer_id"] = val_cand.text
                elif "accountnumber" in key:
                    header["account_number"] = val_cand.text
                elif "ifsccode" in key:
                    header["ifsc_code"] = val_cand.text
                elif "micrcode" in key:
                    header["micr_code"] = val_cand.text
                elif "openingbalance" in key:
                    header["opening_balance"] = _parse_amount(val_cand.text)
                elif "closingbalance" in key:
                    header["closing_balance"] = _parse_amount(val_cand.text)

    txs: List[Dict[str, Any]] = []
    for page_idx, (pw, _, lines) in enumerate(all_page_lines, start=1):
        if layout == "scanned_type1":
            anchors = sorted(
                [ln for ln in lines if (ln.x / pw) < 0.14 and DATE_DMY_DASH_RE.match(ln.text.strip())],
                key=lambda ln: ln.y,
            )
            for idx, anc in enumerate(anchors):
                y0 = anc.y - 12
                y1 = (anchors[idx + 1].y - 10) if idx + 1 < len(anchors) else (anc.y + 85)
                row = [ln for ln in lines if y0 <= ln.y < y1]
                deb = next((_parse_amount(ln.text) for ln in row if 0.64 <= ln.x / pw < 0.76), None)
                cre = next((_parse_amount(ln.text) for ln in row if 0.76 <= ln.x / pw < 0.87), None)
                bal = next((_parse_amount(ln.text) for ln in row if ln.x / pw >= 0.87), None)
                desc = " ".join(ln.text for ln in row if 0.28 <= ln.x / pw < 0.57).strip()
                txs.append(
                    {
                        "row_number": len(txs) + 1,
                        "page_number": page_idx,
                        "transaction_date": anc.text.strip(),
                        "description": desc or None,
                        "transaction_id_or_utr": _extract_utr(desc),
                        "debit": deb,
                        "credit": cre,
                        "balance": bal,
                        "account_number": header.get("account_number"),
                    }
                )
        else:
            anchors = sorted(
                [ln for ln in lines if 0.07 <= (ln.x / pw) < 0.17 and TXN_ID_RE.match(ln.text.strip())],
                key=lambda ln: ln.y,
            )
            for idx, anc in enumerate(anchors):
                y0 = anc.y - 24
                y1 = (anchors[idx + 1].y - 20) if idx + 1 < len(anchors) else (anc.y + 50)
                row = [ln for ln in lines if y0 <= ln.y < y1]
                date_str = next(
                    (ln.text.strip() for ln in row if 0.16 <= ln.x / pw < 0.25 and DATE_DMY_SLASH_RE.match(ln.text.strip())),
                    None,
                )
                crdr = next((ln.text.strip().upper() for ln in row if 0.71 <= ln.x / pw < 0.78), "")
                amt = next((_parse_amount(ln.text) for ln in row if 0.78 <= ln.x / pw < 0.87), None)
                bal = next((_parse_amount(ln.text) for ln in row if ln.x / pw >= 0.87), None)
                desc = " ".join(ln.text for ln in row if 0.46 <= ln.x / pw < 0.71).strip()
                txs.append(
                    {
                        "row_number": len(txs) + 1,
                        "page_number": page_idx,
                        "transaction_id_or_utr": anc.text.strip(),
                        "utr_from_description": _extract_utr(desc),
                        "transaction_date": date_str,
                        "description": desc or None,
                        "cr_dr": crdr or None,
                        "debit": amt if crdr == "DR" else None,
                        "credit": amt if crdr == "CR" else None,
                        "balance": bal,
                        "account_number": header.get("account_number"),
                    }
                )

    return layout, header, txs


def _check_balance_continuity(opening: Optional[float], txs: List[Dict[str, Any]]) -> int:
    if opening is None or not txs:
        return 0
    bal = opening
    mismatches = 0
    for tx in txs:
        deb = tx.get("debit") or 0.0
        cre = tx.get("credit") or 0.0
        rep = tx.get("balance")
        if rep is None:
            continue
        expected = round(bal - deb + cre, 2)
        if abs(expected - round(rep, 2)) > 0.05:
            mismatches += 1
        bal = rep
    return mismatches


def parse_bank_statement(
    filename: str,
    detected_format: str,
    data: bytes,
    column_mapping: Optional[Dict[str, Any]] = None,
) -> ParseResult:
    """Parse Bank Statement CSV or PDF (Digital/Scanned Type 1 & Type 2)."""
    if detected_format == "csv":
        return _parse_bank_csv(data, column_mapping=column_mapping)

    parser_name = "bank_parser"
    version = PARSER_VERSIONS[parser_name]
    warnings: List[str] = []
    errors: List[str] = []

    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:
        return ParseResult(parser_name, version, "failed", 0, None, errors=[f"Failed to open Bank PDF: {exc}"])

    try:
        if len(doc) == 0:
            return ParseResult(parser_name, version, "failed", 0, None, errors=["Bank PDF has 0 pages"])

        p1_text = doc[0].get_text().strip()
        if len(p1_text) >= 40:
            compact = re.sub(r"\s+", "", p1_text.lower())
            if "cr/dr" in compact or "availablebalance" in compact or "txnposteddate" in compact:
                layout = "digital_type2"
                header, txs = _parse_digital_type2(doc)
            elif "txndate" in compact and "debit" in compact and "credit" in compact:
                layout = "digital_type1"
                header, txs = _parse_digital_type1(doc)
            else:
                return ParseResult(
                    parser_name=parser_name,
                    parser_version=version,
                    processing_status="unsupported",
                    extracted_record_count=0,
                    extracted_data={"layout": "unsupported", "page_count": len(doc), "ocr_used": False},
                    warnings=["Bank statement PDF layout did not match supported Type 1 or Type 2 schemas"],
                    errors=["Unsupported bank statement PDF layout"],
                )
            ocr_used = False
        else:
            layout, header, txs = _parse_scanned_bank_pdf(doc)
            ocr_used = True
            if layout == "unsupported":
                return ParseResult(
                    parser_name=parser_name,
                    parser_version=version,
                    processing_status="unsupported",
                    extracted_record_count=0,
                    extracted_data={"layout": "unsupported", "page_count": len(doc), "ocr_used": True},
                    warnings=["Scanned bank PDF layout did not match supported Type 1 or Type 2 schemas"],
                    errors=["Unsupported scanned bank statement PDF layout"],
                )
            warnings.append("OCR fallback applied to scanned bank statement PDF")

        mismatches = _check_balance_continuity(header.get("opening_balance"), txs)
        if mismatches > 0:
            warnings.append(f"Running balance continuity mismatch detected on {mismatches} transaction row(s)")

        status = "success" if txs else "partial"
        if not txs:
            warnings.append("Bank statement header parsed but 0 transaction rows were extracted")

        return ParseResult(
            parser_name=parser_name,
            parser_version=version,
            processing_status=status,
            extracted_record_count=len(txs),
            extracted_data={
                "layout": layout,
                "page_count": len(doc),
                "ocr_used": ocr_used,
                "balance_continuity_mismatches": mismatches,
                "account_summary": header,
                "transactions": txs,
            },
            warnings=warnings,
            errors=errors,
        )
    finally:
        doc.close()
