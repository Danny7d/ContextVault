# ContextVault Control-Plane API (v1)

Base path: `/v1` (plus `/health` at root).

## Authentication & Session Model

Human control-plane authentication uses opaque server-side sessions stored as SHA-256 hashes in `user_sessions` and delivered via cookies:

- **`cv_session`** (`HttpOnly`, `Path=/`, `SameSite=lax` by default, `Secure=true` in `staging`/`production`): carries the 256-bit random session token. Never accessible to JavaScript.
- **`cv_csrf`** (`HttpOnly=false`, `Path=/`, matching `SameSite` and `Secure`): companion CSRF cookie bound to `user_sessions.csrf_token_hash`.
- **CSRF Header:** Cookie-authenticated state-changing requests (`POST`, `PUT`, `PATCH`, `DELETE`) must include `X-CSRF-Token` matching both the `cv_csrf` cookie and the session's stored `csrf_token_hash`, as well as an allowed `Origin` (or `Referer`) when present.
- **Frontend Strategy:** The Next.js API client (`frontend/src/lib/api-client.ts`) always sends `credentials: "include"` and keeps `csrf_token` in JS memory only (rehydrating from `GET /v1/auth/me` after reload). Nothing is written to `localStorage` or `sessionStorage`.

## Endpoints

### Health

- `GET /health` -> `200 OK` (`{"status": "ok", "database": "ok"}`) or `503 Service Unavailable`.

### Auth (`/v1/auth`)

#### `POST /v1/auth/register`
Creates an active user (normalized lowercase email, Argon2id password hash), creates a `user_sessions` row, sets `cv_session` and `cv_csrf` cookies, and returns `201 Created`:

```json
{
  "user": {
    "id": "uuid",
    "email": "alice@example.com",
    "is_active": true,
    "created_at": "2026-12-05T00:00:00Z",
    "updated_at": "2026-12-05T00:00:00Z"
  },
  "csrf_token": "opaque-csrf-token",
  "session_expires_at": "2026-12-12T00:00:00Z"
}
```

- `409 Conflict`: Email already registered (case-insensitive after normalization).
- `422 Unprocessable Content`: Invalid email or password shorter than 8 characters.

#### `POST /v1/auth/login`
Verifies email/password using Argon2id (with dummy verification on missing email), checks `user.is_active`, issues a new session, sets `cv_session` and `cv_csrf` cookies, and returns `200 OK` (`AuthSessionResponse`).

- `401 Unauthorized`: `{"detail": "Invalid email or password"}` for unknown email, wrong password, or inactive account (prevents account enumeration).

#### `POST /v1/auth/logout`
Requires authenticated session + valid `X-CSRF-Token`. Sets `user_sessions.revoked_at`, clears `cv_session` and `cv_csrf` cookies, and returns `200 OK`:

```json
{ "detail": "Logged out" }
```

- `401 Unauthorized`: Missing, expired, or revoked session.
- `403 Forbidden`: Missing/invalid CSRF token, untrusted `Origin`, or inactive account.

#### `GET /v1/auth/me`
Requires authenticated session. Touches `user_sessions.last_used_at`, ensures a valid `cv_csrf` cookie matches the session, and returns `200 OK` (`AuthSessionResponse`).

- `401 Unauthorized`: Missing, expired, or revoked session.
- `403 Forbidden`: User account is inactive (`is_active = false`).

### Applications (`/v1/apps`)

All endpoints require an authenticated session (`cv_session`). Ownership is always derived from the session user (`auth.user.id`); any client-supplied `user_id` is ignored.

- `POST /v1/apps` (CSRF required) -> `201 Created` (`ApplicationResponse`)
  - Body: `{"name": "My App", "slug": "my-app"}` (`slug` optional; auto-derived from `name` if omitted).
  - `409 Conflict` if `(user_id, slug)` already exists for the authenticated user.
- `GET /v1/apps` -> `200 OK` (`{"items": [ApplicationResponse, ...], "total": int}`)
  - Returns only applications owned by the authenticated user.
- `GET /v1/apps/{application_id}` -> `200 OK` (`ApplicationResponse`)
  - Returns `404 Not Found` if missing or owned by another user.
- `PATCH /v1/apps/{application_id}` (CSRF required) -> `200 OK` (`ApplicationResponse`)
  - Body: `{"name"?: "...", "slug"?: "..."}` (at least one field required).
  - Returns `404 Not Found` if missing or owned by another user; `409 Conflict` on duplicate slug for that user.
- `DELETE /v1/apps/{application_id}` (CSRF required) -> `204 No Content`
  - Deletes the owned application and cascades child rows (`namespaces`, `agents`, `api_usage_logs`, etc.).
  - Returns `404 Not Found` if missing or owned by another user.

### Namespaces (`/v1/apps/{application_id}/namespaces` & `/v1/namespaces`)

All endpoints require a valid human session (`cv_session`) and verify ownership of the parent application. Unowned or nonexistent resources return `404 Not Found`.

- `POST /v1/apps/{application_id}/namespaces` (CSRF required) -> `201 Created` (`NamespaceResponse`)
  - Body: `{"name": "Support Docs", "slug": "support-docs", "description": "..."}` (`slug` optional; auto-derived from `name` if omitted; client-supplied `application_id` is ignored).
  - `409 Conflict` if `(application_id, slug)` already exists.
- `GET /v1/apps/{application_id}/namespaces` -> `200 OK` (`{"items": [NamespaceResponse, ...], "total": int}`)
- `GET /v1/namespaces/{namespace_id}` -> `200 OK` (`NamespaceResponse`)
- `PATCH /v1/namespaces/{namespace_id}` (CSRF required) -> `200 OK` (`NamespaceResponse`)
  - Body: `{"name"?: "...", "slug"?: "...", "description"?: "..." | null}` (at least one field required).
- `DELETE /v1/namespaces/{namespace_id}` (CSRF required) -> `204 No Content`

### Agents (`/v1/apps/{application_id}/agents` & `/v1/agents`)

Control-plane routes require a valid human session (`cv_session`) and application ownership.

- `POST /v1/apps/{application_id}/agents` (CSRF required) -> `201 Created` (`AgentResponse`)
  - Body: `{"name": "triage-bot", "description": "...", "is_active": true}` (`is_active` defaults to `true`; client-supplied `application_id` is ignored).
  - `409 Conflict` if `(application_id, name)` already exists.
- `GET /v1/apps/{application_id}/agents` -> `200 OK` (`{"items": [AgentResponse, ...], "total": int}`)
- `GET /v1/agents/{agent_id}` -> `200 OK` (`AgentResponse`)
- `PATCH /v1/agents/{agent_id}` (CSRF required) -> `200 OK` (`AgentResponse`)
  - Body: `{"name"?: "...", "description"?: "..." | null, "is_active"?: bool}` (at least one field required).
- `DELETE /v1/agents/{agent_id}` (CSRF required) -> `204 No Content`

### Agent-to-Namespace Permissions

Agents start with zero namespace access. Permissions are explicit and constrained to the same application via composite foreign keys.

- `PUT /v1/agents/{agent_id}/namespaces/{namespace_id}/permissions` (CSRF required) -> `200 OK` (`AgentNamespacePermissionResponse`)
  - Body: `{"can_read": false, "can_write": false, "can_delete": false}` (all flags default to `false` so omitted flags never accidentally grant or retain prior permissions).
  - Returns `404 Not Found` if either the agent or namespace is missing or owned by another user; returns `400 Bad Request` if the owned agent and namespace belong to different applications.
- `GET /v1/agents/{agent_id}/namespaces` -> `200 OK` (`{"items": [AgentNamespacePermissionResponse, ...], "total": int}`)
- `DELETE /v1/agents/{agent_id}/namespaces/{namespace_id}/permissions` (CSRF required) -> `204 No Content`

### API Keys (`/v1/agents/{agent_id}/keys` & `/v1/keys`)

API keys use format `cv_live_<8-hex-prefix>_<secret>` with 256-bit secret entropy and are stored exclusively as `HMAC-SHA256(API_KEY_PEPPER, raw_key)` digests.

- `POST /v1/agents/{agent_id}/keys` (CSRF required) -> `201 Created` (`ApiKeyCreateResponse`)
  - Body: `{"name": "prod-worker", "expires_at": "2027-01-01T00:00:00Z" | null}` (`expires_at` must be in the future if set).
  - Returns `api_key` **once** in the response body; it is never stored in plaintext or returned again.
- `GET /v1/agents/{agent_id}/keys` -> `200 OK` (`{"items": [ApiKeyResponse, ...], "total": int}`)
- `GET /v1/keys/{key_id}` -> `200 OK` (`ApiKeyResponse`)
- `DELETE /v1/keys/{key_id}` (CSRF required) -> `200 OK` (`ApiKeyResponse`)
  - Immediately revokes the key (`revoked_at` set to UTC timestamp) while retaining audit linkage.

### Machine Authentication & Introspection

Machine endpoints authenticate exclusively via `Authorization: Bearer cv_live_<prefix>_<secret>` (human session cookies are rejected). Invalid format, unknown prefix, wrong secret, revoked key, expired key, and inactive agent all return a uniform `401 Unauthorized` (`{"detail": "Invalid API key"}`).

Machine responses include fixed-window rate-limit headers (`X-RateLimit-Limit`, `X-RateLimit-Remaining`, `X-RateLimit-Reset`) and return `429 Too Many Requests` with `Retry-After` when `AGENT_RATE_LIMIT_REQUESTS_PER_MINUTE` is exceeded. Authenticated machine requests are logged to `api_usage_logs` without credentials.

- `GET /v1/agents/me` (Bearer API key required) -> `200 OK` (`AgentMeResponse`)
  - Returns `agent_id`, `application_id`, `agent_name`, `api_key_id`, `key_prefix`, and explicit `permissions`.

## Production Deployment Arrangement

1. **Recommended (Same-Site Subdomains):**
   - Frontend: `https://app.contextvault.dev`
   - Backend: `https://api.contextvault.dev`
   - Configure `CORS_ORIGINS=https://app.contextvault.dev`, `SESSION_COOKIE_SAMESITE=lax`, `SESSION_COOKIE_SECURE=true`, `SESSION_COOKIE_DOMAIN=.contextvault.dev`.
   - `SameSite=Lax` cookies work seamlessly across subdomains without opening cross-site cookie transmission, while `Origin` + `X-CSRF-Token` enforce CSRF protection.
2. **Alternative (Separate Origins, e.g., Vercel + Separate API Domain):**
   - Frontend: `https://contextvault.vercel.app`
   - Backend: `https://api.contextvault.dev`
   - Configure `CORS_ORIGINS=https://contextvault.vercel.app` (exact origin, never `*`), `SESSION_COOKIE_SAMESITE=none`, `SESSION_COOKIE_SECURE=true`, and keep `SESSION_COOKIE_DOMAIN` unset (host-only cookie on API domain).
   - The frontend sends `credentials: "include"` and keeps `csrf_token` in JS memory fetched from `/v1/auth/me` or login/register responses, sending it via `X-CSRF-Token`.
