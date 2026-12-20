"""Offline OCR engine wrapper using RapidOCR (ONNX Runtime)."""

from dataclasses import dataclass
from functools import lru_cache
from typing import List, Optional, Tuple

import pymupdf
from rapidocr_onnxruntime import RapidOCR


@dataclass
class OcrLine:
    text: str
    x: float
    y: float
    x2: float
    y2: float
    confidence: float


@lru_cache(maxsize=1)
def get_ocr_engine() -> RapidOCR:
    """Lazy-initialize and cache the RapidOCR engine."""
    return RapidOCR()


def ocr_image_bytes(image_bytes: bytes) -> List[OcrLine]:
    """Run offline OCR on raw image bytes and return positioned text lines."""
    engine = get_ocr_engine()
    result, _ = engine(image_bytes)
    lines: List[OcrLine] = []
    if not result:
        return lines
    for entry in result:
        box, text, score = entry[0], str(entry[1]), float(entry[2])
        xs = [float(pt[0]) for pt in box]
        ys = [float(pt[1]) for pt in box]
        lines.append(
            OcrLine(
                text=text,
                x=min(xs),
                y=min(ys),
                x2=max(xs),
                y2=max(ys),
                confidence=score,
            )
        )
    lines.sort(key=lambda ln: (round(ln.y / 10.0), ln.x))
    return lines


def ocr_pdf_page(page: pymupdf.Page, dpi: int = 160) -> List[OcrLine]:
    """Rasterize a PyMuPDF page and run RapidOCR on it."""
    pix = page.get_pixmap(dpi=dpi)
    return ocr_image_bytes(pix.tobytes("png"))


def extract_pdf_page_text_with_ocr_fallback(
    pdf_bytes: bytes, page_index: int = 0, min_text_chars: int = 40, dpi: int = 160
) -> Tuple[str, bool, Optional[str]]:
    """Extract text from a single PDF page, falling back to OCR when digital text is absent."""
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        if page_index >= len(doc):
            return "", False, "Page index out of range"
        page = doc[page_index]
        text = page.get_text().strip()
        if len(text) >= min_text_chars:
            return text, False, None
        lines = ocr_pdf_page(page, dpi=dpi)
        joined = "\n".join(ln.text for ln in lines)
        return joined, True, None
    except Exception as exc:
        return "", False, str(exc)
    finally:
        doc.close()
