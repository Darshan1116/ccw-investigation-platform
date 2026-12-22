# Database Schema — Cyber Crime Wing Investigation Platform (Foundation)

Engine: Local PostgreSQL (`127.0.0.1:5432`)
Primary keys: UUID (`uuid.uuid4`)
Timestamps: `TIMESTAMPTZ` stored in UTC.
Migrations: Managed with Alembic (`backend/alembic/versions/0001_initial_foundation.py`).

---

## Entity Relationship Overview

```
users (1) ──< (N) sessions
users (1) ──< (N) cases (created_by)
cases (1) ──  (0..1) case_folders (unique FK)
cases (1) ──< (N) case_access >── (N) users
users (0..1) ──< (N) audit_events >── (0..1) cases
users (1) ──< (N) system_settings (updated_by)
```

---

## Tables

### 1. `users`
| Column | Type | Constraints / Default |
| --- | --- | --- |
| `id` | `UUID` | PK |
| `username` | `VARCHAR(150)` | NOT NULL, UNIQUE, indexed (`ix_users_username`) |
| `password_hash` | `VARCHAR(255)` | NOT NULL (Argon2id PHC string) |
| `role` | `VARCHAR(20)` | NOT NULL, `CHECK (role IN ('admin', 'officer'))` |
| `is_active` | `BOOLEAN` | NOT NULL, default `true` |
| `failed_attempts` | `INTEGER` | NOT NULL, default `0` |
| `locked_until` | `TIMESTAMPTZ` | NULL |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |

### 2. `sessions`
Server-side session rows backing JWT `jti` for immediate revocation and sliding inactivity expiration.

| Column | Type | Constraints / Default |
| --- | --- | --- |
| `id` | `UUID` | PK |
| `user_id` | `UUID` | NOT NULL, FK -> `users.id` (`ON DELETE CASCADE`), indexed (`ix_sessions_user_id`) |
| `token_jti` | `VARCHAR(64)` | NOT NULL, UNIQUE |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `last_activity_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `expires_at` | `TIMESTAMPTZ` | NOT NULL |
| `revoked` | `BOOLEAN` | NOT NULL, default `false` |

### 3. `cases`
| Column | Type | Constraints / Default |
| --- | --- | --- |
| `id` | `UUID` | PK |
| `crime_number` | `VARCHAR(120)` | NOT NULL, UNIQUE |
| `crime_date` | `TIMESTAMPTZ` | NOT NULL |
| `police_station` | `VARCHAR(200)` | NOT NULL |
| `district` | `VARCHAR(150)` | NOT NULL |
| `description` | `TEXT` | NOT NULL |
| `status` | `VARCHAR(20)` | NOT NULL, default `'open'`, `CHECK (status IN ('open','under_review','closed','reopened'))` |
| `created_by` | `UUID` | NOT NULL, FK -> `users.id`, indexed (`ix_cases_created_by`) |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |

### 4. `case_folders`
One-to-one mapping between a case and a validated read-only evidence directory inside `EVIDENCE_ROOTS`.

| Column | Type | Constraints / Default |
| --- | --- | --- |
| `id` | `UUID` | PK |
| `case_id` | `UUID` | NOT NULL, UNIQUE, FK -> `cases.id` (`ON DELETE CASCADE`) |
| `folder_path` | `TEXT` | NOT NULL (resolved realpath) |
| `assigned_by` | `UUID` | NOT NULL, FK -> `users.id` |
| `assigned_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |

### 5. `case_access`
| Column | Type | Constraints / Default |
| --- | --- | --- |
| `id` | `UUID` | PK |
| `case_id` | `UUID` | NOT NULL, FK -> `cases.id` (`ON DELETE CASCADE`), indexed (`ix_case_access_case_id`) |
| `user_id` | `UUID` | NOT NULL, FK -> `users.id` (`ON DELETE CASCADE`), indexed (`ix_case_access_user_id`) |
| `permission` | `VARCHAR(10)` | NOT NULL, `CHECK (permission IN ('view', 'edit'))` |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |
| — | `UNIQUE` | `uq_case_access_case_id_user_id (case_id, user_id)` |

### 6. `audit_events`
Append-only, hash-chained audit log protected by PostgreSQL trigger and transaction-scoped advisory locks (`pg_advisory_xact_lock`).

| Column | Type | Constraints / Default |
| --- | --- | --- |
| `id` | `UUID` | PK |
| `user_id` | `UUID` | NULL, FK -> `users.id`, indexed (`ix_audit_events_user_id`) |
| `case_id` | `UUID` | NULL, FK -> `cases.id`, indexed (`ix_audit_events_case_id`) |
| `event_type` | `VARCHAR(100)` | NOT NULL, indexed (`ix_audit_events_event_type`) |
| `source_reference` | `VARCHAR(255)` | NULL |
| `machine_name` | `VARCHAR(255)` | NOT NULL |
| `details` | `JSONB` | NOT NULL, default `'{}'::jsonb` |
| `occurred_at` | `TIMESTAMPTZ` | NOT NULL, indexed (`ix_audit_events_occurred_at`) |
| `previous_hash` | `VARCHAR(64)` | NOT NULL (64-char hex SHA-256; `"0"*64` for genesis) |
| `event_hash` | `VARCHAR(64)` | NOT NULL (`SHA256(previous_hash + canonical_json)`) |

**Immutability Trigger**:
- Function `prevent_audit_events_mutation()` raises an exception on any row-level `UPDATE` or `DELETE`.
- Trigger `trg_audit_events_no_update_delete` (`BEFORE UPDATE OR DELETE ON audit_events FOR EACH ROW`).

### 7. `system_settings`
| Column | Type | Constraints / Default |
| --- | --- | --- |
| `id` | `UUID` | PK |
| `key` | `VARCHAR(150)` | NOT NULL, UNIQUE |
| `value` | `JSONB` | NOT NULL |
| `version` | `INTEGER` | NOT NULL, default `1` |
| `updated_by` | `UUID` | NOT NULL, FK -> `users.id` |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` |

---

## Future Hardening: PostgreSQL Row-Level Security (RLS)
Row-level security is currently enforced at the application authorization layer (`app/auth/dependencies.py`) and is omitted from the initial migration to avoid complexity with pooled sessions and system-level queries. As a future hardening step, PostgreSQL RLS policies can be enabled on `cases`, `case_folders`, and `case_access` by setting `SET LOCAL app.current_user_id` and `app.current_user_role` per request inside `get_db()`.

---

## Module 2 — Evidence Router, Persistence & Rejection Tables (`0002_evidence_router`)

> [!NOTE]
> **Migration Status:** `0002_evidence_router.py` has been created and statically verified against SQLAlchemy ORM models, constraint names, foreign keys, and the Alembic revision graph (single head: `0002_evidence_router`). **PostgreSQL migration execution and live runtime PostgreSQL integration testing remain pending** until PostgreSQL 15+ and `backend/.venv` are configured.

Additive migration `backend/alembic/versions/0002_evidence_router.py` (`down_revision = "0001_initial_foundation"`) introduces five tables without modifying Member 1's foundation tables. All tables use UUID primary keys, UTC `TIMESTAMPTZ` columns, and foreign keys to `cases.id` (`ON DELETE CASCADE`) and/or `users.id`.

### Blueprint Logical-to-Physical Naming Mapping

These are logical naming mappings only — **not** separate physical database tables:

| Blueprint logical name | Current physical table | Purpose |
| --- | --- | --- |
| `evidence_files` | `evidence_records` | Primary ingested evidence file metadata, SHA-256 hash, parser version, row counts, and summary metadata (one primary row per `(case_id, file_hash_sha256, parser_version)`). |
| `evidence_records` | `evidence_normalized_records` | Individual canonical extracted rows with `source_file`, `source_sheet`, `source_page`, `source_row`, `source_sha256`, `record_hash_sha256`, `event_timestamp`, and `payload` JSONB. |
| `import_errors` | `evidence_rejected_rows` | Structured rejected rows / parse errors preserving source coordinates, `error_code`, `error_message`, and `raw_payload` JSONB. |

### Additional Module 2 Tables
- `evidence_inventory_items` — files discovered during read-only folder scans (`UNIQUE(case_id, relative_path, file_hash_sha256)` named `uq_evidence_inventory_items_case_path_hash`; preserves `duplicate_status`, `duplicate_of_id`, `import_status`, and `evidence_record_id`).
- `evidence_import_jobs` — officer-confirmed import batches (`partial UNIQUE INDEX uq_evidence_import_jobs_case_idempotency` on `(case_id, idempotency_key) WHERE idempotency_key IS NOT NULL`; tracks counters, `retry_count`, `heartbeat_at`, `file_results`, `warnings`, `errors`).

### Key Retry-Safe Unique Constraints (PostgreSQL 15+)
- `evidence_records`: `uq_evidence_records_case_hash_parser` on `(case_id, file_hash_sha256, parser_version)`.
- `evidence_inventory_items`: `uq_evidence_inventory_items_case_path_hash` on `(case_id, relative_path, file_hash_sha256)`.
- `evidence_normalized_records`: `uq_evidence_normalized_records_norm_source_loc` on `(evidence_record_id, record_type, source_sheet, source_page, source_row)` with `NULLS NOT DISTINCT`.
- `evidence_rejected_rows`: `uq_evidence_rejected_rows_rejected_source_err` on `(evidence_record_id, source_sheet, source_page, source_row, error_code)` with `NULLS NOT DISTINCT`.
- Optional `external_ref` columns on `evidence_import_jobs`, `evidence_records`, and `evidence_inventory_items` carry a single `UNIQUE` constraint (`uq_<table>_external_ref`, nullable) for backward compatibility with standalone `job-*` / `evd-*` / `file-*` IDs.

### Cross-Case Identifier Storage Note
The Blueprint mentions optional `identifiers` and `case_identifiers` tables. **Those tables are not currently created in `0002_evidence_router`.** The current implementation computes cross-case indicator matches (`phone_number`, `imei`, `imsi`, `ip_address`, `account_number`, `utr`, `email`) directly from `evidence_normalized_records.payload` JSONB across cases the requesting user is authorized to view. Indexed global identifier tables may be introduced in a future scaling migration if multi-case volume warrants it.

> **Disclaimer:** Shared identifiers returned by `GET /api/cases/{case_id}/cross-case-links` indicate investigative leads requiring officer validation and do not establish a connection between individuals or cases.

---

## Module 3 — AI Intelligence Tables (`0003_ai_intelligence`)

Additive migration `backend/alembic/versions/0003_ai_intelligence.py` (`down_revision = "0002_evidence_router"`) introduces eight case-scoped tables without altering any Member 1 or Member 2 tables:

- `model_sessions` — local LLM invocation audit metadata (`provider`, `model_name`, `purpose`, `status`, `latency_ms`, `error_code`).
- `chat_sessions` — case-isolated chat sessions (`case_id`, `created_by`, `title`, `language`).
- `chat_messages` — messages with `role`, `tool_name`, `tool_args`, `tool_result_summary`, `citations` JSONB, `grounding_status` (`verified` | `partial` | `unsupported` | `not_applicable`), and `model_name`.
- `chat_summaries` — persisted structured case summaries with `evidence_fingerprint` and validated `citations`.
- `investigation_plans` — versioned plans (`UNIQUE(case_id, version)`, `parent_plan_id`, `status` in `active` | `superseded`, `evidence_fingerprint`, `trigger_reason`). Earlier versions are never overwritten or deleted.
- `plan_steps` — recommended steps (`priority` in `High` | `Medium` | `Low`, `status` in `Proposed` | `Approved` | `Rejected` | `Completed`, `officer_decision`, `decided_by`, `decided_at`, `citations`).
- `plan_changes` — change history explaining additions, updates, reassessments, superseding versions, and preserved officer approvals.
- `generated_documents` — metadata for generated PDF/DOCX reports (`document_type`, `format`, `version`, `filename`, `storage_path`, `sha256`, `size_bytes`).
