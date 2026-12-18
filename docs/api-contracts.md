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
