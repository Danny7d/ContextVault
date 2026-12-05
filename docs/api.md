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
