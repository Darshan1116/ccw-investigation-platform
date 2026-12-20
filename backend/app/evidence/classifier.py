"""Content-based evidence category classification for Module 2."""

import csv
from dataclasses import dataclass, field
import io
import re
from typing import List, Set

import pymupdf

from app.evidence.ocr import ocr_pdf_page

WHATSAPP_LINE_RE = re.compile(
    r"^\[?\d{1,2}[/-]\d{1,2}[/-]\d{2,4},?\s+\d{1,2}:\d{2}(?::\d{2})?(?:\s?[apAP][mM])?\]?\s[-–]\s"
)

CDR_STRONG_COLS: Set[str] = {
    "calling_number",
    "called_number",
    "caller_id",
    "callee_id",
    "call_timestamp",
    "call_duration_seconds",
    "call_duration_sec",
    "cell_tower_id",
    "imei",
    "imsi",
}

IPDR_STRONG_COLS: Set[str] = {
    "subscriber_id",
    "session_id",
    "source_ip",
    "destination_ip",
    "src_ip",
    "dst_ip",
    "source_port",
    "destination_port",
    "src_port",
    "dst_port",
    "bytes_uploaded",
    "bytes_downloaded",
    "start_timestamp",
    "end_timestamp",
}

BANK_STRONG_COLS: Set[str] = {
    "transaction_date",
    "txn_date",
    "value_date",
    "description",
    "narration",
    "debit",
    "credit",
    "debit_amount",
    "credit_amount",
    "balance",
    "available_balance",
    "utr",
    "transaction_id",
    "cr_dr",
}


@dataclass
class ClassificationResult:
    evidence_category: str
    confidence: str  # high, medium, uncertain
    warnings: List[str] = field(default_factory=list)
    used_ocr_for_classification: bool = False


def _normalize_col(col: str) -> str:
    return re.sub(r"\s+", "_", col.strip().lower())


def _classify_csv(data: bytes) -> ClassificationResult:
    try:
        text = data[:131072].decode("utf-8-sig", errors="replace")
        reader = csv.reader(io.StringIO(text))
        header = next(reader, None)
    except Exception as exc:
        return ClassificationResult("unknown", "uncertain", [f"CSV header read failed: {exc}"])

    if not header or len(header) < 2:
        return ClassificationResult("unknown", "uncertain", ["CSV lacks a multi-column header row"])

    cols = {_normalize_col(c) for c in header if c.strip()}
    if not cols:
        return ClassificationResult("unknown", "uncertain", ["CSV header columns are empty"])

    cdr_hits = len(cols & CDR_STRONG_COLS)
    ipdr_hits = len(cols & IPDR_STRONG_COLS)
    bank_hits = len(cols & BANK_STRONG_COLS)

    scores = {
        "cdr_csv": cdr_hits,
        "ipdr_csv": ipdr_hits,
        "bank_statement_csv": bank_hits,
    }
    matched = [(cat, sc) for cat, sc in scores.items() if sc >= 3]
    matched.sort(key=lambda x: x[1], reverse=True)

    if len(matched) == 0:
        return ClassificationResult(
            "unknown",
            "uncertain",
            [f"CSV columns {sorted(list(cols))[:10]} did not strongly match CDR, IPDR, or Bank schemas"],
        )
    if len(matched) >= 2 and matched[0][1] == matched[1][1]:
        return ClassificationResult(
            "ambiguous",
            "uncertain",
            [f"CSV header matched multiple categories equally: {matched}"],
        )
    if len(matched) >= 2 and (matched[0][1] - matched[1][1]) <= 1 and matched[1][1] >= 4:
        return ClassificationResult(
            "ambiguous",
            "uncertain",
            [f"CSV header showed close overlap between categories: {matched}"],
        )

    best_cat, best_score = matched[0]
    conf = "high" if best_score >= 4 else "medium"
    return ClassificationResult(best_cat, conf)


def _classify_txt(data: bytes) -> ClassificationResult:
    text = data[:65536].decode("utf-8-sig", errors="replace")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return ClassificationResult("unknown", "uncertain", ["Text file has no non-empty lines"])

    wa_matches = sum(1 for ln in lines[:50] if WHATSAPP_LINE_RE.match(ln))
    if wa_matches >= 2 or (wa_matches == 1 and "end-to-end encrypted" in lines[0].lower()):
        return ClassificationResult("whatsapp_txt", "high")

    return ClassificationResult(
        "unknown",
        "uncertain",
        ["Plain text did not match WhatsApp export timestamp syntax"],
    )


def _classify_pdf(data: bytes) -> ClassificationResult:
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:
        return ClassificationResult("general_pdf", "uncertain", [f"PDF header invalid or unreadable: {exc}"])

    try:
        if len(doc) == 0:
            return ClassificationResult("general_pdf", "uncertain", ["PDF has 0 pages"])
        p1_text = doc[0].get_text().strip()
        used_ocr = False
        if len(p1_text) < 40:
            ocr_lines = ocr_pdf_page(doc[0], dpi=150)
            p1_text = " ".join(ln.text for ln in ocr_lines)
            used_ocr = True

        compact = re.sub(r"\s+", "", p1_text.lower())
        spaced = re.sub(r"\s+", " ", p1_text.lower())

        caf_signals = [
            "customerapplicationform",
            "cafnumber",
            "cafno",
            "d-kyc",
            "allottedmobilenumber",
            "imsinumber",
            "imsino",
            "pointofsale",
            "activationofficer",
        ]
        bank_signals = [
            "accountstatement",
            "openingbalance",
            "closingbalance",
            "ifsccode",
            "micrcode",
            "availablebalance",
            "txndate",
            "txnposteddate",
            "valuedate",
            "chequeno",
        ]

        caf_score = sum(1 for s in caf_signals if s in compact)
        bank_score = sum(1 for s in bank_signals if s in compact)

        if caf_score >= 2 and bank_score >= 2 and abs(caf_score - bank_score) <= 1:
            return ClassificationResult(
                "ambiguous",
                "uncertain",
                [f"PDF matched both CAF ({caf_score}) and Bank Statement ({bank_score}) indicators"],
                used_ocr_for_classification=used_ocr,
            )
        if caf_score >= 2:
            return ClassificationResult("caf_pdf", "high", used_ocr_for_classification=used_ocr)
        if bank_score >= 2:
            return ClassificationResult("bank_statement_pdf", "high", used_ocr_for_classification=used_ocr)

        if "account statement" in spaced and ("debit" in spaced or "credit" in spaced):
            return ClassificationResult("bank_statement_pdf", "medium", used_ocr_for_classification=used_ocr)

        return ClassificationResult("general_pdf", "high", used_ocr_for_classification=used_ocr)
    finally:
        doc.close()


def classify_evidence(
    detected_format: str, data: bytes, is_corrupted: bool = False
) -> ClassificationResult:
    """Classify digital evidence category strictly from file content and format."""
    if is_corrupted:
        if detected_format in ("docx", "xlsx", "pdf"):
            return ClassificationResult(
                detected_format if detected_format != "pdf" else "general_pdf",
                "uncertain",
                ["File container/signature appears corrupted; routing to parser for diagnostic error reporting"],
            )
        return ClassificationResult("unknown", "uncertain", ["File is corrupted"])

    if detected_format == "csv":
        return _classify_csv(data)
    if detected_format == "txt":
        return _classify_txt(data)
    if detected_format == "pdf":
        return _classify_pdf(data)
    if detected_format == "docx":
        return ClassificationResult("docx", "high")
    if detected_format == "xlsx":
        return ClassificationResult("xlsx", "high")
    if detected_format in ("png", "jpg", "tiff", "bmp", "webp"):
        return ClassificationResult("scanned_image", "high")
    if detected_format in ("json", "jsonl", "xml"):
        return ClassificationResult(
            "unknown",
            "uncertain",
            [f"Structured {detected_format.upper()} does not map to a primary target category without schema rules"],
        )

    return ClassificationResult("unknown", "uncertain", [f"No category mapping for format '{detected_format}'"])
