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
