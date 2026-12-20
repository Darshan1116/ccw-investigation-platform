"""Format detection (magic bytes + structural probing) and read-only streaming SHA-256 hashing."""

from dataclasses import dataclass
import hashlib
import io
import json
from pathlib import Path
from typing import Optional
import zipfile

_HASH_CHUNK_SIZE = 65536  # 64 KiB streaming read buffer (matches app.integrity.hashing)

SUPPORTED_FORMATS = {
    "csv",
    "pdf",
    "txt",
    "docx",
    "xlsx",
    "xls_legacy",
    "png",
    "jpg",
    "tiff",
    "bmp",
    "webp",
    "json",
    "jsonl",
    "xml",
}


@dataclass
class FileIdentification:
    sha256: str
    size_bytes: int
    detected_format: str
    is_supported: bool
    is_corrupted: bool = False
    note: Optional[str] = None


def compute_sha256(data: bytes) -> str:
    """Compute lowercase hex SHA-256 digest for raw file bytes."""
    return hashlib.sha256(data).hexdigest()


def compute_sha256_file_stream(path: str | Path) -> str:
    """Compute lowercase hex SHA-256 digest of a file in read-only streaming mode.

    Uses the exact same algorithm and chunk size as `app.integrity.hashing.sha256_file`
    without requiring SQLAlchemy/FastAPI imports when used in standalone parser tests.
    """
    target = Path(path)
    digest = hashlib.sha256()
    with target.open("rb") as handle:
        while chunk := handle.read(_HASH_CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def _detect_zip_office_format(data: bytes, ext: str) -> tuple[str, bool, Optional[str]]:
    """Inspect ZIP central directory to distinguish DOCX, XLSX, or generic/corrupt ZIP."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = set(zf.namelist())
            if "word/document.xml" in names:
                return "docx", False, None
            if "xl/workbook.xml" in names:
                return "xlsx", False, None
            if "[Content_Types].xml" in names:
                if any(n.startswith("word/") for n in names):
                    return "docx", False, None
                if any(n.startswith("xl/") for n in names):
                    return "xlsx", False, None
            return "zip_unsupported", False, "ZIP archive is neither DOCX nor XLSX"
    except zipfile.BadZipFile:
        if ext in (".docx", ".xlsx"):
            return ext.lstrip("."), True, f"File has {ext} extension but is not a valid ZIP/OOXML container"
        return "corrupted_zip", True, "Invalid ZIP signature"


def _looks_like_text(sample: bytes) -> Optional[str]:
    """Check if bytes decode cleanly as UTF-8 / UTF-16 / Latin-1 text without NUL control bytes."""
    if not sample:
        return None
    if sample.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return sample.decode("utf-16")
        except UnicodeDecodeError:
            return None
    if b"\x00" in sample:
        return None
    try:
        return sample.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            return sample.decode("cp1252")
        except UnicodeDecodeError:
            return None


def _is_json_line(line: str) -> bool:
    try:
        json.loads(line)
        return True
    except json.JSONDecodeError:
        return False


def _detect_text_subformat(data: bytes, ext: str) -> str:
    """Distinguish CSV, JSON, JSONL, XML, or plain TXT from decoded content."""
    text = _looks_like_text(data[:65536])
    if text is None:
        return "binary_unsupported"

    stripped = text.lstrip()
    if not stripped:
        return "txt"

    if stripped.startswith("<"):
        if stripped.startswith("<?xml") or "</" in stripped[:1000]:
            return "xml"

    if stripped.startswith("{") or stripped.startswith("["):
        full_text = _looks_like_text(data) or text
        try:
            json.loads(full_text)
            return "json"
        except json.JSONDecodeError:
            lines = [ln.strip() for ln in full_text.splitlines() if ln.strip()]
            if lines and all(_is_json_line(ln) for ln in lines[:10]):
                return "jsonl"

    lines = [ln for ln in text.splitlines() if ln.strip()]
    if ext == ".csv":
        return "csv"
    if lines and ext != ".txt":
        first = lines[0]
        if "," in first and len(lines) >= 2 and "," in lines[1]:
            return "csv"
    if len(lines) >= 2 and ext not in (".txt", ".log"):
        if lines[0].count(",") >= 2 and lines[1].count(",") == lines[0].count(","):
            return "csv"

    return "txt"


def _identify_with_known_hash(
    filename: str,
    sample_data: bytes,
    size_bytes: int,
    sha256: str,
    *,
    is_truncated_sample: bool = False,
) -> FileIdentification:
    """Identify file format from magic bytes/sample while preserving exact full-file SHA-256."""
    ext = Path(filename).suffix.lower()

    if size_bytes == 0:
        return FileIdentification(
            sha256=sha256,
            size_bytes=0,
            detected_format="empty",
            is_supported=False,
            is_corrupted=True,
            note="Uploaded file is empty (0 bytes)",
        )

    head = sample_data[:16]

    if head.startswith(b"%PDF"):
        return FileIdentification(sha256=sha256, size_bytes=size_bytes, detected_format="pdf", is_supported=True)
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return FileIdentification(sha256=sha256, size_bytes=size_bytes, detected_format="png", is_supported=True)
    if head.startswith(b"\xff\xd8\xff"):
        return FileIdentification(sha256=sha256, size_bytes=size_bytes, detected_format="jpg", is_supported=True)
    if head.startswith((b"II*\x00", b"MM\x00*")):
        return FileIdentification(sha256=sha256, size_bytes=size_bytes, detected_format="tiff", is_supported=True)
    if head.startswith(b"BM"):
        return FileIdentification(sha256=sha256, size_bytes=size_bytes, detected_format="bmp", is_supported=True)
    if head.startswith(b"RIFF") and sample_data[8:12] == b"WEBP":
        return FileIdentification(sha256=sha256, size_bytes=size_bytes, detected_format="webp", is_supported=True)

    if head.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        if is_truncated_sample:
            fmt = ext.lstrip(".") if ext in (".docx", ".xlsx") else "zip_unsupported"
            return FileIdentification(
                sha256=sha256,
                size_bytes=size_bytes,
                detected_format=fmt,
                is_supported=(fmt in SUPPORTED_FORMATS),
                is_corrupted=False,
                note="ZIP/OOXML central directory inspection skipped for oversized file",
            )
        fmt, corrupted, note = _detect_zip_office_format(sample_data, ext)
        return FileIdentification(
            sha256=sha256,
            size_bytes=size_bytes,
            detected_format=fmt,
            is_supported=(fmt in SUPPORTED_FORMATS),
            is_corrupted=corrupted,
            note=note,
        )

    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        if ext == ".xlsx":
            return FileIdentification(
                sha256=sha256,
                size_bytes=size_bytes,
                detected_format="xls_legacy",
                is_supported=False,
                is_corrupted=True,
                note="OLE2 legacy binary (.xls/.doc) mislabelled with .xlsx extension",
            )
        return FileIdentification(
            sha256=sha256,
            size_bytes=size_bytes,
            detected_format="ole2_legacy",
            is_supported=False,
            note="Legacy OLE2 binary office format (.doc/.xls) is unsupported; convert to .docx/.xlsx",
        )

    if head.startswith((b"MZ", b"\x7fELF", b"\x1f\x8b", b"Rar!", b"7z\xbc\xaf")):
        return FileIdentification(
            sha256=sha256,
            size_bytes=size_bytes,
            detected_format="binary_unsupported",
            is_supported=False,
            note="Executable or unsupported binary archive",
        )

    if ext in (".pdf", ".docx", ".xlsx", ".png", ".jpg", ".jpeg", ".tiff", ".bmp", ".webp"):
        return FileIdentification(
            sha256=sha256,
            size_bytes=size_bytes,
            detected_format=ext.lstrip("."),
            is_supported=True,
            is_corrupted=True,
            note=f"File extension {ext} does not match expected binary file signature (likely corrupted)",
        )

    text_fmt = _detect_text_subformat(sample_data, ext)
    is_sup = text_fmt in SUPPORTED_FORMATS
    return FileIdentification(
        sha256=sha256,
        size_bytes=size_bytes,
        detected_format=text_fmt,
        is_supported=is_sup,
        note=None if is_sup else "Unrecognised binary or unsupported text payload",
    )


def identify_file(filename: str, data: bytes) -> FileIdentification:
    """Identify file format using magic bytes and structural content inspection."""
    return _identify_with_known_hash(
        filename=filename,
        sample_data=data,
        size_bytes=len(data),
        sha256=compute_sha256(data),
        is_truncated_sample=False,
    )


def identify_file_from_path(
    path: str | Path,
    *,
    sha256: Optional[str] = None,
    header_sample_bytes: int = 2 * 1024 * 1024,
) -> FileIdentification:
    """Identify a file on disk using streaming SHA-256 and bounded header reading.

    Always computes a genuine SHA-256 digest even for files exceeding upload/parse limits.
    """
    target = Path(path)
    size_bytes = target.stat().st_size
    digest = sha256 if sha256 is not None else compute_sha256_file_stream(target)
    if size_bytes == 0:
        return _identify_with_known_hash(target.name, b"", 0, digest)
    with target.open("rb") as handle:
        sample = handle.read(header_sample_bytes)
    truncated = size_bytes > len(sample)
    return _identify_with_known_hash(
        target.name,
        sample,
        size_bytes,
        digest,
        is_truncated_sample=truncated,
    )
