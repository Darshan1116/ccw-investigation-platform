"""General document parser for DOCX, XLSX (with row/sheet traceability), General PDF, and Scanned Images."""

import io
from typing import Any, Dict, List, Optional
import zipfile

import docx
import openpyxl
import pymupdf
from PIL import Image

from app.evidence.config import PARSER_VERSIONS
from app.evidence.ocr import ocr_image_bytes, ocr_pdf_page
from app.evidence.parsers.base import ParseResult


def _parse_docx(data: bytes) -> ParseResult:
    parser_name = "document_parser"
    version = PARSER_VERSIONS[parser_name]
    warnings: List[str] = []

    try:
        doc = docx.Document(io.BytesIO(data))
    except Exception as exc:
        return ParseResult(
            parser_name=parser_name,
            parser_version=version,
            processing_status="failed",
            extracted_record_count=0,
            extracted_data=None,
            errors=[f"Corrupted or unreadable DOCX file: {exc}"],
        )

    paragraphs = [p.text.strip() for p in doc.paragraphs if p.text and p.text.strip()]
    tables: List[List[List[str]]] = []
    for tbl in doc.tables:
        rows = [[cell.text.strip() for cell in row.cells] for row in tbl.rows]
        tables.append(rows)

    ocr_media_texts: List[Dict[str, Any]] = []
    if not paragraphs and not tables:
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                media_files = sorted(
                    n
                    for n in zf.namelist()
                    if n.startswith("word/media/")
                    and n.lower().endswith((".png", ".jpg", ".jpeg", ".bmp", ".tiff"))
                )
                for mf in media_files[:10]:
                    lines = ocr_image_bytes(zf.read(mf))
                    ocr_media_texts.append(
                        {"media_file": mf, "text": "\n".join(ln.text for ln in lines)}
                    )
                if media_files:
                    warnings.append(
                        f"DOCX contained 0 XML text paragraphs; applied OCR to {len(ocr_media_texts)} embedded media image(s)"
                    )
        except Exception as exc:
            warnings.append(f"Failed to inspect embedded DOCX media: {exc}")

    return ParseResult(
        parser_name=parser_name,
        parser_version=version,
        processing_status="success",
        extracted_record_count=len(paragraphs) + len(tables) + len(ocr_media_texts),
        extracted_data={
            "document_type": "docx",
            "paragraph_count": len(paragraphs),
            "table_count": len(tables),
            "ocr_used": len(ocr_media_texts) > 0,
            "paragraphs": paragraphs,
            "tables": tables,
            "ocr_embedded_media": ocr_media_texts,
        },
        warnings=warnings,
    )


def _parse_xlsx(
    data: bytes,
    column_mapping: Optional[Dict[str, Any]] = None,
) -> ParseResult:
    parser_name = "document_parser"
    version = PARSER_VERSIONS[parser_name]
    warnings: List[str] = []

    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:
        return ParseResult(
            parser_name=parser_name,
            parser_version=version,
            processing_status="failed",
            extracted_record_count=0,
            extracted_data=None,
            errors=[f"Corrupted or unsupported XLSX workbook: {exc}"],
        )

    try:
        sheets_data: Dict[str, Any] = {}
        total_rows = 0
        for name in wb.sheetnames:
            ws = wb[name]
            rows: List[List[Any]] = []
            row_numbers: List[int] = []
            for excel_row_no, row in enumerate(ws.iter_rows(values_only=True), start=1):
                if any(cell is not None for cell in row):
                    normalized_row = [
                        cell if cell is None or isinstance(cell, (int, float, bool, str)) else str(cell)
                        for cell in row
                    ]
                    rows.append(normalized_row)
                    row_numbers.append(excel_row_no)
            sheet_info: Dict[str, Any] = {
                "non_empty_row_count": len(rows),
                "rows": rows,
                "row_numbers": row_numbers,
            }
            if column_mapping and rows:
                header = [str(c) if c is not None else "" for c in rows[0]]
                sheet_info["header"] = header
                sheet_info["applied_column_mapping"] = column_mapping
            sheets_data[name] = sheet_info
            total_rows += len(rows)

        return ParseResult(
            parser_name=parser_name,
            parser_version=version,
            processing_status="success",
            extracted_record_count=total_rows,
            extracted_data={
                "document_type": "xlsx",
                "sheet_count": len(wb.sheetnames),
                "sheet_names": list(wb.sheetnames),
                "sheets": sheets_data,
            },
            warnings=warnings,
        )
    finally:
        wb.close()


def _parse_general_pdf(data: bytes) -> ParseResult:
    parser_name = "document_parser"
    version = PARSER_VERSIONS[parser_name]
    warnings: List[str] = []

    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:
        return ParseResult(
            parser_name=parser_name,
            parser_version=version,
            processing_status="failed",
            extracted_record_count=0,
            extracted_data=None,
            errors=[f"Corrupted or unreadable PDF: {exc}"],
        )

    try:
        if len(doc) == 0:
            return ParseResult(
                parser_name=parser_name,
                parser_version=version,
                processing_status="failed",
                extracted_record_count=0,
                extracted_data=None,
                errors=["PDF has 0 pages"],
            )

        pages: List[Dict[str, Any]] = []
        ocr_pages: List[int] = []
        for idx, page in enumerate(doc):
            txt = page.get_text().strip()
            used_ocr = False
            if len(txt) < 40:
                lines = ocr_pdf_page(page, dpi=150)
                txt = "\n".join(ln.text for ln in lines)
                used_ocr = True
                ocr_pages.append(idx + 1)
            pages.append(
                {
                    "page_number": idx + 1,
                    "ocr_used": used_ocr,
                    "char_count": len(txt),
                    "text": txt,
                }
            )

        if ocr_pages:
            warnings.append(f"OCR fallback applied to page(s): {ocr_pages}")

        return ParseResult(
            parser_name=parser_name,
            parser_version=version,
            processing_status="success",
            extracted_record_count=len(pages),
            extracted_data={
                "document_type": "pdf",
                "page_count": len(pages),
                "ocr_used": len(ocr_pages) > 0,
                "pages": pages,
            },
            warnings=warnings,
        )
    finally:
        doc.close()


def _parse_scanned_image(detected_format: str, data: bytes) -> ParseResult:
    parser_name = "document_parser"
    version = PARSER_VERSIONS[parser_name]
    warnings: List[str] = []

    try:
        with Image.open(io.BytesIO(data)) as im:
            im.verify()
        with Image.open(io.BytesIO(data)) as im:
            width, height = im.size
            mode = im.mode
            img_format = im.format
    except Exception as exc:
        return ParseResult(
            parser_name=parser_name,
            parser_version=version,
            processing_status="failed",
            extracted_record_count=0,
            extracted_data=None,
            errors=[f"Corrupted or unreadable image ({detected_format}): {exc}"],
        )

    lines = ocr_image_bytes(data)
    text_lines = [
        {
            "line_number": idx + 1,
            "page_number": 1,
            "text": ln.text,
            "confidence": round(ln.confidence, 4),
            "bbox": [round(ln.x, 1), round(ln.y, 1), round(ln.x2, 1), round(ln.y2, 1)],
        }
        for idx, ln in enumerate(lines)
    ]
    if not text_lines:
        warnings.append("Image opened cleanly but OCR detected no readable text")

    return ParseResult(
        parser_name=parser_name,
        parser_version=version,
        processing_status="success",
        extracted_record_count=len(text_lines),
        extracted_data={
            "document_type": "scanned_image",
            "image_format": img_format,
            "width": width,
            "height": height,
            "mode": mode,
            "ocr_used": True,
            "extracted_text": "\n".join(ln["text"] for ln in text_lines),
            "ocr_lines": text_lines,
        },
        warnings=warnings,
    )


def parse_document(
    filename: str,
    detected_format: str,
    evidence_category: str,
    data: bytes,
    column_mapping: Optional[Dict[str, Any]] = None,
) -> ParseResult:
    """Dispatch DOCX, XLSX, general PDF, or scanned image to the appropriate extractor."""
    if detected_format == "docx":
        return _parse_docx(data)
    if detected_format == "xlsx":
        return _parse_xlsx(data, column_mapping=column_mapping)
    if detected_format == "pdf":
        return _parse_general_pdf(data)
    if detected_format in ("png", "jpg", "tiff", "bmp", "webp") or evidence_category == "scanned_image":
        return _parse_scanned_image(detected_format, data)

    return ParseResult(
        parser_name="document_parser",
        parser_version=PARSER_VERSIONS["document_parser"],
        processing_status="unsupported",
        extracted_record_count=0,
        extracted_data=None,
        errors=[f"Unsupported document format '{detected_format}'"],
    )
