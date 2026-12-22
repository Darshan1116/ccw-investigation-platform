# API Contracts — Cyber Crime Wing Investigation Platform (Foundation)

All endpoints bind strictly to `127.0.0.1` and return a uniform JSON envelope:

```json
{
  "status": "success | error",
  "data": {},
  "error": null
}
```

When `status` is `"error"`, `data` is always `{}` and `error` has the shape:

```json
{
  "code": "ERROR_CODE",
  "message": "Human-readable description",
  "details": null
}
```

Stack traces and internal exceptions are never exposed.

---

## Standard Error Codes

| HTTP Status | Code | Meaning |
| --- | --- | --- |
| 400 | `PATH_NOT_ALLOWED` | Folder/path outside `EVIDENCE_ROOTS`, traversal (`..`), symlink escape, or invalid file target |
| 401 | `AUTH_INVALID` | Missing/invalid bearer token, bad credentials, inactive/locked user, or revoked session |
| 401 | `SESSION_EXPIRED` | Token expired or idle longer than `SESSION_INACTIVITY_MINUTES` |
| 403 | `FORBIDDEN` | Insufficient role or missing case access permission |
| 404 | `CASE_NOT_FOUND` | Case ID does not exist |
| 404 | `USER_NOT_FOUND` | Target user ID does not exist |
| 404 | `FOLDER_NOT_ASSIGNED` | Case has no assigned evidence folder |
| 404 | `SETTING_NOT_FOUND` | Setting key does not exist |
| 409 | `USERNAME_EXISTS` | Username already registered |
| 409 | `CRIME_NUMBER_EXISTS` | Case `crime_number` already exists |
| 422 | `INVALID_STATE_TRANSITION` | Disallowed case status transition |
| 422 | `VALIDATION_ERROR` | Request schema or business validation failure |
| 503 | `DB_UNAVAILABLE` | Database health check failed |
| 500 | `INTERNAL_ERROR` | Unexpected server failure (no stack trace) |

---

## 1. Health

### `GET /api/health`
Public liveness and database connectivity check.

**Success Response (`200`)**
```json
{
  "status": "success",
  "data": {
    "status": "healthy",
    "database": "connected"
  },
  "error": null
}
```

---

## 2. Authentication (`/api/auth`)

### `POST /api/auth/login`
Verifies Argon2id password, enforces 5-attempt lockout (15 min), and creates a short-lived JWT backed by a `sessions` row. Returns generic `401 AUTH_INVALID` on unknown username, wrong password, inactive account, or active lock.

**Request**
```json
{
  "username": "officer_arun",
  "password": "StrongPassword!123"
}
```

**Success Response (`200`)**
```json
{
  "status": "success",
  "data": {
    "access_token": "<jwt>",
    "token_type": "bearer",
    "expires_at": "2026-12-17T09:30:00Z",
    "user": {
      "id": "b6d1e8c4-...",
      "username": "officer_arun",
      "role": "officer",
      "is_active": true,
      "created_at": "2026-12-17T08:00:00Z"
    }
  },
  "error": null
}
```

**Error (`401 AUTH_INVALID`)**
```json
{
  "status": "error",
  "data": {},
  "error": {
    "code": "AUTH_INVALID",
    "message": "Invalid username or password, or account temporarily locked.",
    "details": null
  }
}
```

### `POST /api/auth/logout`
Requires `Authorization: Bearer <jwt>`. Immediately marks the server-side session `revoked = true`.

**Success Response (`200`)**
```json
{
  "status": "success",
  "data": {
    "logged_out": true
  },
  "error": null
}
```

### `GET /api/auth/me`
Requires `Authorization: Bearer <jwt>`. Validates token, revocation, expiry, and `SESSION_INACTIVITY_MINUTES`, and refreshes `last_activity_at`.

**Success Response (`200`)**
```json
{
  "status": "success",
  "data": {
    "id": "b6d1e8c4-...",
    "username": "officer_arun",
    "role": "officer",
    "is_active": true,
    "created_at": "2026-12-17T08:00:00Z"
  },
  "error": null
}
```

---

## 3. Users (`/api/users`) — Admin Only

All `/api/users` routes require role `admin` (`403 FORBIDDEN` otherwise).

### `POST /api/users`
Create a user (`admin` or `officer`). Password is stored as an Argon2id hash.

**Request**
```json
{
  "username": "officer_priya",
  "password": "StrongPassword!123",
  "role": "officer",
  "is_active": true
}
```

**Success Response (`201`)**
```json
{
  "status": "success",
  "data": {
    "id": "c7a2f1d0-...",
    "username": "officer_priya",
    "role": "officer",
    "is_active": true,
    "failed_attempts": 0,
    "locked_until": null,
    "created_at": "2026-12-17T08:05:00Z"
  },
  "error": null
}
```
Errors: `409 USERNAME_EXISTS`, `422 VALIDATION_ERROR`.

### `GET /api/users`
List all users without `password_hash`.

**Success Response (`200`)**
```json
{
  "status": "success",
  "data": {
    "users": [ ... ]
  },
  "error": null
}
```

### `PATCH /api/users/{user_id}`
Activate/deactivate a user or change role. Deactivating revokes active sessions.

**Request**
```json
{
  "role": "admin",
  "is_active": true
}
```
Errors: `404 USER_NOT_FOUND`, `422 VALIDATION_ERROR`.

---

## 4. Cases & Folder Assignment (`/api/cases`)

### `POST /api/cases`
Create a case in `open` status (any authenticated user).

**Request**
```json
{
  "crime_number": "CCW-2026-0001",
  "crime_date": "2026-12-10T09:30:00Z",
  "police_station": "Cyber Crime PS - Chennai Central",
  "district": "Chennai",
  "description": "UPI phishing complaint."
}
```

**Success Response (`201`)**
```json
{
  "status": "success",
  "data": {
    "id": "d21a...",
    "crime_number": "CCW-2026-0001",
    "crime_date": "2026-12-10T09:30:00Z",
    "police_station": "Cyber Crime PS - Chennai Central",
    "district": "Chennai",
    "description": "UPI phishing complaint.",
    "status": "open",
    "created_by": "b6d1...",
    "created_at": "2026-12-17T08:10:00Z",
    "updated_at": "2026-12-17T08:10:00Z",
    "folder": null
  },
  "error": null
}
```
Errors: `409 CRIME_NUMBER_EXISTS`.

### `GET /api/cases`
Admins see all cases; officers see only cases they created or were granted access to.

### `GET /api/cases/{case_id}`
Requires `view` access (creator, explicit `case_access` grant, or `admin`). Returns `403 FORBIDDEN` without leaking case data if unauthorized.

### `PATCH /api/cases/{case_id}`
Requires `edit` access (`created_by`, explicit `edit` grant, or `admin`).
Valid transitions:
- `open` -> `under_review` | `closed`
- `under_review` -> `open` | `closed`
- `closed` -> `reopened` (requires `reason`)
- `reopened` -> `under_review` | `closed`

Errors: `422 INVALID_STATE_TRANSITION`, `422 VALIDATION_ERROR`, `403 FORBIDDEN`, `404 CASE_NOT_FOUND`.

### `POST /api/cases/{case_id}/reopen`
Requires `edit` access. Transitions a `closed` case to `reopened` with a mandatory reason.

**Request**
```json
{
  "reason": "New bank mule trail received from nodal officer."
}
```
Errors: `422 INVALID_STATE_TRANSITION` (if not `closed`), `422 VALIDATION_ERROR`.

### `POST /api/cases/{case_id}/access` — Admin Only
Grants or updates explicit `view` or `edit` permission for a user on a case.

**Request**
```json
{
  "user_id": "c7a2f1d0-...",
  "permission": "view"
}
```
Errors: `403 FORBIDDEN`, `404 CASE_NOT_FOUND`, `404 USER_NOT_FOUND`.

### `POST /api/cases/{case_id}/folder`
Requires `edit` access for initial assignment. Changing an existing folder requires `admin` role and a mandatory `reason`. Resolves `realpath`, verifies directory exists inside `EVIDENCE_ROOTS`, and blocks traversal/symlinks escaping `EVIDENCE_ROOTS`.

**Request**
```json
{
  "folder_path": "C:\\ccw_evidence_root\\case_2026_001",
  "reason": "Optional on first assignment; required for admin reassignment"
}
```
Errors: `400 PATH_NOT_ALLOWED`, `403 FORBIDDEN`, `422 VALIDATION_ERROR`.

### `GET /api/cases/{case_id}/history`
Requires `view` access. Returns chronological audit events for `case_id`.

---

## 5. Audit Trail (`/api/audit`) — Admin Only

### `GET /api/audit`
Filterable, paginated audit log (`admin` only).
Query params: `case_id`, `user_id`, `event_type`, `from_date`, `to_date`, `limit` (1..200, default 50), `offset` (>=0).

**Success Response (`200`)**
```json
{
  "status": "success",
  "data": {
    "items": [ ... ],
    "total": 14,
    "limit": 50,
    "offset": 0
  },
  "error": null
}
```

### `GET /api/audit/verify`
Recomputes the SHA-256 hash chain from genesis (`0` x 64) across all `audit_events` (`admin` only).

**Success Response (`200`)**
```json
{
  "status": "success",
  "data": {
    "valid": true,
    "checked_count": 14,
    "first_broken_event_id": null,
    "reason": null
  },
  "error": null
}
```
When tampered, `valid` is `false` and `first_broken_event_id` identifies the first invalid event UUID.

---

## 6. System Settings (`/api/settings`) — Admin Only

### `GET /api/settings/{key}`
Returns the current versioned JSONB configuration entry for `key`. Error: `404 SETTING_NOT_FOUND`.

### `PUT /api/settings/{key}`
Creates (`version = 1`) or updates (`version += 1`) the JSONB value for `key` and records an audit event.

**Request**
```json
{
  "value": {
    "high_risk_threshold": 80,
    "medium_risk_threshold": 45
  }
}
```

---

## 7. Module 2 — Evidence Router, Records & Analytics

> [!NOTE]
> **Integration Status:** Module 2 parsers, classifier, OCR wrapper, streaming SHA-256 hashing, folder scanner, standalone JSON workflow, persistence adapter, rejected-row CSV export, Pydantic schemas, and analytics logic are implemented and verified offline (no PostgreSQL). **PostgreSQL migration (`0002_evidence_router`), live FastAPI HTTP routing, RBAC/case-access runtime checks, and PostgreSQL persistence remain pending** until local PostgreSQL 15+ and `backend/.venv` dependencies are available.

All Module 2 endpoints return the standard `{ "status": "success | error", "data": {}, "error": null }` envelope and enforce authentication + case-level authorization (`require_case_access("view" | "edit")` or equivalent body-based `_verify_case_access()`).

### Identifier Distinction (Critical for Member 3 Citations)
- `record_id` — UUID of an **individual normalized record** row in `evidence_normalized_records` (`evidence_normalized_records.id`).
- `evidence_record_id` / `evidence_file_id` — UUID of the **parent evidence file** row in `evidence_records` (`evidence_records.id`). `evidence_file_id` is provided as an explicit alias of `evidence_record_id` for Blueprint Section 5.5/5.6 citation compatibility.
- `source_row` / `row_number` — 1-based row number in the source file (`row_number` aliases `source_row` in `SourceRef`).

### 7.1 `GET /api/cases/{case_id}/evidence` vs `GET /api/cases/{case_id}/records`
- `GET /api/cases/{case_id}/evidence` returns **evidence file metadata** (`evidence_records`: filename, SHA-256, category, parser version, processing status, row counts). It is an additional file-listing endpoint and **not** a substitute for `/records`.
- `GET /api/cases/{case_id}/records` is the official Blueprint endpoint returning **individual normalized records** (`evidence_normalized_records`) with SQL-level filtering and pagination.

### 7.2 Official Member 2 Endpoints

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| `POST` | `/api/cases/{case_id}/scan` | `edit` | Read-only recursive scan of assigned folder (streaming SHA-256, format detection, duplicate tracking; no parsing). Body: `FolderScanRequest`. Response: `FolderScanResponse`. |
| `GET` | `/api/cases/{case_id}/inventory` | `view` | List scanned inventory items. Query filters: `evidence_category`, `scan_status`, `duplicate_status`. Response: `CaseInventoryResponse`. |
| `POST` | `/api/evidence/confirm-import` | `edit` (on `body.case_id`) | Confirm selected ready inventory files (`confirmation.confirmed: true`) and queue isolated background import job. Body: `ConfirmImportRequest` (optional `idempotency_key`, `column_mapping`). Response: `ConfirmImportResponse`. |
| `GET` | `/api/import-jobs/{job_id}` | `view` (on `job.case_id`) | Retrieve job status, counters, per-file results, warnings, errors, timestamps. Response: `ImportJobStatusResponse`. |
| `GET` | `/api/cases/{case_id}/records` | `view` | Retrieve paginated normalized records from `evidence_normalized_records`. Response: `CaseRecordsResponse`. |
| `POST` | `/api/analytics/number-profile` | `view` (on `body.case_id`) | Phone number activity profile across CDR, CAF, and WhatsApp records with `SourceRef` citations. Body: `NumberProfileRequest`. Response: `NumberProfileResponse`. |
| `POST` | `/api/analytics/top-contacts` | `view` (on `body.case_id`) | Top N contacts ranked by `call_count` or `total_duration_seconds` with `SourceRef` citations. Body: `TopContactsRequest`. Response: `TopContactsResponse`. |
| `POST` | `/api/analytics/time-window` | `view` (on `body.case_id`) | Chronological normalized events inside `[start_time, end_time]` (UTC) with optional entity filters. Body: `TimeWindowRequest`. Response: `TimeWindowResponse`. |
| `POST` | `/api/analytics/call-bank-match` | `view` (on `body.case_id`) | Temporal correlation between CDR calls and bank transactions within `window_minutes`. Body: `CallBankMatchRequest`. Response: `CallBankMatchResponse` (includes factual correlation disclaimer `note`). |
| `GET` | `/api/cases/{case_id}/cross-case-links` | `view` (+ authorized sibling cases only) | Shared indicators (`phone_number`, `imei`, `imsi`, `ip_address`, `account_number`, `utr`, `email`) with other cases the actor can view. Response: `CrossCaseLinksResponse` (includes mandatory lead-not-proof disclaimer `note`). |

### 7.3 Additional Module 2 Endpoints

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| `POST` | `/api/import-jobs/{job_id}/retry` | `edit` (on `job.case_id`) | Safely retry a `failed` or `completed_with_errors` job (idempotent primary record & row deduplication). |
| `POST` | `/api/cases/{case_id}/evidence/upload` | `edit` | Case-scoped direct upload preserving immutable original bytes. |
| `POST` | `/api/v1/evidence/upload` | `edit` (on form `case_id`) | Case-scoped v1 direct upload alias preserving immutable original bytes. |
| `GET` | `/api/cases/{case_id}/evidence` | `view` | List primary evidence **file metadata** records (`evidence_records`). |
| `GET` | `/api/v1/evidence/{evidence_id}` | `view` | Retrieve file metadata by UUID or `external_ref`. |
| `GET` | `/api/v1/evidence/{evidence_id}/result` | `view` | Retrieve reconstructed canonical `extracted_data` JSON. |
| `GET` | `/api/v1/evidence/{evidence_id}/rejected-rows` | `view` | Retrieve structured rejected rows (`format=json` default, or downloadable formula-safe `format=csv`). |
| `POST` | `/api/evidence/column-mapping/preview` | authenticated | Validate and preview custom CSV/XLSX column mappings prior to import. |

### 7.4 `GET /api/cases/{case_id}/records` Details
- **Query parameters:**
  - `record_type` (`str | None`) — e.g., `cdr_record`, `ipdr_record`, `bank_transaction`, `caf_record`, `whatsapp_message`, `xlsx_row`, `pdf_page`, `docx_paragraph`, `docx_table`, `ocr_line`.
  - `evidence_file_id` (`UUID | None`) — filter by parent evidence file UUID (`evidence_normalized_records.evidence_record_id`).
  - `evidence_record_id` (`UUID | None`) — backward-compatible alias for `evidence_file_id` (if both are supplied with different values, returns `422 VALIDATION_ERROR`).
  - `start_time` / `end_time` (`datetime | None`) — UTC-normalized inclusive bounds on `event_timestamp` (`start_time > end_time` returns `422 VALIDATION_ERROR`).
  - `limit` (`int`, default `50`, `1..500`) and `offset` (`int`, default `0`, `>=0`) — invalid bounds return `422 VALIDATION_ERROR`.
- **Pagination:** `total` is computed via an independent SQL `COUNT(*)` over the filtered query; `LIMIT` and `OFFSET` are executed in SQL.
- **Success Response (`200`):**
```json
{
  "status": "success",
  "data": {
    "case_id": "<case-uuid>",
    "total": 120,
    "limit": 50,
    "offset": 0,
    "items": [
      {
        "record_id": "<normalized-record-uuid>",
        "evidence_record_id": "<parent-evidence-file-uuid>",
        "evidence_file_id": "<parent-evidence-file-uuid>",
        "record_type": "cdr_record",
        "source_file": "telecom/synthetic_cdr_records.csv",
        "source_sheet": null,
        "source_page": null,
        "source_row": 1,
        "source_sha256": "<64-char-hex>",
        "record_hash_sha256": "<64-char-hex>",
        "event_timestamp": "2026-06-01T08:09:36+00:00",
        "payload": { "...": "..." },
        "is_valid": true
      }
    ]
  },
  "error": null
}
```
- **Errors:** `401 AUTH_INVALID` / `SESSION_EXPIRED`, `403 FORBIDDEN`, `404 CASE_NOT_FOUND`, `422 VALIDATION_ERROR`.

### 7.5 `SourceRef` Citation Schema (All 5 Analytics APIs)
```json
{
  "record_id": "<evidence_normalized_records.id UUID or null>",
  "evidence_record_id": "<evidence_records.id UUID>",
  "evidence_file_id": "<evidence_records.id UUID>",
  "record_type": "cdr_record",
  "source_file": "telecom/synthetic_cdr_records.csv",
  "source_sheet": null,
  "source_page": null,
  "source_row": 2,
  "row_number": 2,
  "source_sha256": "<64-char-hex>"
}
```

### 7.6 Cross-Case Links Mandatory Disclaimer
`GET /api/cases/{case_id}/cross-case-links` always returns:
```json
"note": "Shared identifiers indicate investigative leads requiring officer validation and do not establish a connection between individuals or cases."
```
Only cases the requesting user is authorized to view (`admin`: all cases; `officer`: own or explicitly granted cases) are included in cross-case comparisons.

---

## 8. Module 3 — AI Intelligence Module (`/api/ai`)

All Module 3 endpoints return the standard `{ "status": "success | error", "data": {}, "error": null }` envelope, communicate strictly with local offline runtimes (`AI_PROVIDER=ollama` on loopback, or `mock` for tests), and enforce existing authentication + case-level authorization (`view` or `edit`).

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| `GET` | `/api/ai/health` | public | Check local LLM runtime reachability, configured model availability, and status (`healthy` / `degraded` / `unavailable`). |
| `POST` | `/api/ai/chat` | `view` (on `body.case_id`) | Evidence-grounded, case-isolated AI chat (English, Tamil, Tanglish) using allow-listed Member 2 tools and DB-validated citations. |
| `GET` | `/api/ai/cases/{case_id}/sessions` | `view` | List AI chat sessions belonging to the case. |
| `GET` | `/api/ai/sessions/{session_id}/messages` | `view` (on `session.case_id`) | Retrieve chronological chat messages, tool metadata, grounding status, and citations. |
| `POST` | `/api/ai/cases/{case_id}/summary` | `edit` | Generate and persist a structured case summary separating verified facts, evidence, patterns, leads, missing info, and unverified assumptions. |
| `GET` | `/api/ai/cases/{case_id}/summaries` | `view` | List persisted case summaries. |
| `POST` | `/api/ai/cases/{case_id}/plans` | `edit` | Generate an initial/new versioned investigation plan with `Proposed` steps, priorities, prerequisites, and citations. |
| `POST` | `/api/ai/cases/{case_id}/plans/revise` | `edit` | Reassess evidence fingerprint and create plan `Version N+1`, preserving earlier versions (`superseded`) and officer-decided steps. |
| `GET` | `/api/ai/cases/{case_id}/plans` | `view` | List all investigation plan versions (newest first) with steps and change history. |
| `GET` | `/api/ai/cases/{case_id}/plans/{plan_id}` | `view` | Retrieve a specific investigation plan version belonging to `case_id`. |
| `POST` | `/api/ai/plans/{plan_id}/steps/{step_id}/decision` | `edit` (on `plan.case_id`) | Record officer decision (`Approved` / `Rejected` / `Completed`) with mandatory note. |
| `POST` | `/api/ai/cases/{case_id}/documents` | `edit` | Generate a PDF or DOCX report (`case_summary`, `evidence_analysis`, `investigation_plan`, `progress_report`) with SHA-256 metadata. |
| `GET` | `/api/ai/cases/{case_id}/documents` | `view` | List generated report metadata for a case. |
| `GET` | `/api/ai/documents/{document_id}/download` | `view` (on `doc.case_id`) | Download a generated PDF/DOCX report with storage path containment verification. |
