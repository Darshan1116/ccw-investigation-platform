"""Configuration settings for CyberInvest AI Module 2 (Evidence Router & Analytics)."""

import os
from pathlib import Path

APP_NAME = "CyberInvest AI – Module 2: Evidence Router"
APP_VERSION = "1.1.0"

# Base directories (standalone persistence preserved alongside PostgreSQL)
BACKEND_DIR = Path(__file__).resolve().parents[2]
STORAGE_DIR = BACKEND_DIR / "storage"
ORIGINALS_DIR = STORAGE_DIR / "originals"
RESULTS_DIR = STORAGE_DIR / "results"
LOGS_DIR = STORAGE_DIR / "logs"
WORKFLOW_DIR = STORAGE_DIR / "workflow"
DEFAULT_EVIDENCE_INBOX_DIR = BACKEND_DIR / "evidence_inbox"

# Isolated standalone mapping of case_id -> folder root (used ONLY by JsonFileWorkflowRepository)
CASE_ASSIGNED_FOLDERS: dict[str, Path] = {}

# Parser versions (bumped when parser output schema changes)
ROUTER_VERSION = "1.1.0"
PARSER_VERSIONS = {
    "cdr_parser": "1.1.0",
    "ipdr_parser": "1.1.0",
    "caf_parser": "1.1.0",
    "whatsapp_parser": "1.1.0",
    "bank_parser": "1.1.0",
    "document_parser": "1.1.0",
    "unparsed": "1.0.0",
}

# Upload & parsing size limit (bytes) - 100 MB.
# NOTE: Streaming SHA-256 hashing is performed independently even when files exceed this limit.
MAX_UPLOAD_SIZE_BYTES = int(os.environ.get("EVIDENCE_MAX_UPLOAD_SIZE_BYTES", str(100 * 1024 * 1024)))

# Default stale threshold for interrupted/running import jobs (minutes)
IMPORT_JOB_STALE_MINUTES = int(os.environ.get("IMPORT_JOB_STALE_MINUTES", "30"))

# Header sample size used for lightweight identification/classification of oversized files
SCAN_HEADER_SAMPLE_BYTES = 2 * 1024 * 1024  # 2 MiB


def ensure_storage_dirs() -> None:
    """Create runtime standalone storage directories if they do not exist."""
    for directory in (STORAGE_DIR, ORIGINALS_DIR, RESULTS_DIR, LOGS_DIR, WORKFLOW_DIR):
        directory.mkdir(parents=True, exist_ok=True)
