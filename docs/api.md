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

### Memories (`/v1/memories`)

Machine data-plane endpoints authenticate exclusively via `Authorization: Bearer cv_live_<prefix>_<secret>` (`CurrentAgent`). Human session cookies are rejected (`401 Unauthorized`).

Every operation enforces:
1. Valid, non-revoked, non-expired API key and `agent.is_active = true`.
2. Namespace belongs to `agent.application_id` (cross-application namespaces/memories return `404 Not Found` to prevent cross-tenant enumeration).
3. Explicit `agent_namespace_permissions` grant for the operation (`can_read`, `can_write`, or `can_delete`; missing grants return `403 Forbidden`).

Responses (`MemoryResponse`) **never** return embedding vectors, API key hashes, or internal fields:

```json
{
  "id": "uuid",
  "application_id": "uuid",
  "namespace_id": "uuid",
  "created_by_agent_id": "uuid",
  "subject_id": "cust_12345",
  "content": "Customer prefers email communication.",
  "metadata": { "source": "support_conversation" },
  "tags": ["communication", "preference"],
  "importance_score": 0.8,
  "version": 1,
  "expires_at": null,
  "created_at": "2026-12-05T00:00:00Z",
  "updated_at": "2026-12-05T00:00:00Z"
}
```

#### `POST /v1/memories`
Ingests a memory into an authorized namespace (`can_write`) and synchronously generates and persists its 1536-dim `pgvector` embedding in a single atomic transaction.

- **Optional Header:** `Idempotency-Key` (1–255 chars, scoped per authenticated `agent_id`).
  - Replaying the same key + identical canonical payload returns the original `201 Created` response with `X-Idempotency-Replayed: true` without re-embedding or inserting a duplicate memory.
  - Reusing the same key with a different payload returns `409 Conflict`.
  - Simultaneous duplicate in-flight requests return `409 Conflict` with `Retry-After: 1`.
  - Failed attempts (including embedding timeouts/errors) roll back the memory transaction and release the `in_progress` lock so safe retries succeed.
  - Completed idempotency records expire after `IDEMPOTENCY_TTL_HOURS` (default `24`).
- **Validation Rules:**
  - `application_id` and `created_by_agent_id` are always derived from `CurrentAgent` (client-supplied values are ignored).
  - `content`: required, non-blank, max `MEMORY_MAX_CONTENT_LENGTH` chars (default `32768`).
  - `subject_id`: optional, non-blank after strip, max `255` chars, no control characters.
  - `metadata`: JSON object (`dict`), keys non-empty <= 128 chars, serialized UTF-8 size <= 16,384 bytes, finite JSON values only.
  - `tags`: list of non-blank strings, deduplicated preserving order, max `32` tags, each <= `64` chars.
  - `importance_score`: finite float in `[0.0, 1.0]` (default `0.5`).
  - `expires_at`: optional timezone-aware timestamp strictly in the future (normalized to UTC).
- **Error Responses:** `401`, `403`, `404`, `409` (idempotency conflict/in-progress), `422` (validation), `429` (rate limit), `503` (embedding provider unavailable), `504` (embedding timeout).

#### `GET /v1/memories`
Lists active, non-expired (`archived_at IS NULL AND (expires_at IS NULL OR expires_at > now())`) memories across namespaces where the agent has `can_read`.

- **Query Parameters:**
  - `namespace_id` (UUID, optional): validates ownership (`404` if missing/other app) and `can_read` (`403` if denied).
  - `subject_id` (string, optional): exact match for customer/entity isolation.
  - `tags` (repeated or comma-separated strings, optional): matches memories containing all specified tags (`@>`).
  - `created_after`, `created_before`, `expires_before` (timezone-aware ISO-8601 datetimes, optional; naive timestamps return `422`). `expires_before` filters non-expired memories with `expires_at IS NOT NULL AND expires_at <= expires_before`.
  - `limit` (1–100, default `20`), `offset` (>= 0, default `0`).
- **Ordering & Pagination:** Deterministic ordering by `(created_at DESC, id DESC)`. Returns `{"items": [...], "total": int, "limit": int, "offset": int, "has_more": bool}`.

#### `GET /v1/memories/{memory_id}`
Retrieves a single active, non-expired memory (`can_read`). Returns `403` if the agent lacks `can_read` on the memory's namespace, or `404` if nonexistent, cross-tenant, expired, or archived.

#### `PATCH /v1/memories/{memory_id}`
Updates mutable fields (`content`, `metadata`, `tags`, `importance_score`, `expires_at`, plus optional `expected_version` for optimistic concurrency control) on an active, non-expired memory (`can_write`).

- Rejects empty patches, `null` for non-nullable fields (`content`, `metadata`, `tags`, `importance_score`), and immutable fields (`id`, `application_id`, `namespace_id`, `created_by_agent_id`, `version`, `created_at`, `updated_at`) with `422`. `expires_at: null` clears expiration.
- Re-embeds `content` **only** when `content` actually changes; metadata/tag/importance/expiry-only updates skip the embedding provider.
- Uses PostgreSQL `FOR UPDATE` row locking and increments `version` atomically; returns `409 Conflict` when `expected_version` does not match.

#### `DELETE /v1/memories/{memory_id}`
Hard-deletes a memory (`can_delete`) and cascades deletion to `memory_embeddings` (`ON DELETE CASCADE`). Returns `204 No Content`, `403` if lacking `can_delete`, or `404` if missing or owned by another application. (Soft deletion is not used in MVP.)

#### `POST /v1/memories/search`
Executes hybrid memory retrieval (`CurrentAgent`, `can_read`) combining **pgvector cosine similarity** and **PostgreSQL full-text search** via **Reciprocal Rank Fusion (RRF)**.

Request body:

```json
{
  "query": "What communication preferences does this customer have?",
  "namespace_id": "uuid",
  "subject_id": "cust_12345",
  "tags": ["preference"],
  "created_after": null,
  "created_before": null,
  "expires_before": null,
  "limit": 10,
  "offset": 0
}
```

- **Permission & Isolation Semantics:**
  - `namespace_id` provided: verifies namespace belongs to `agent.application_id` (`404` otherwise) and agent holds `can_read` (`403` otherwise).
  - `namespace_id` omitted: searches strictly across namespaces where the agent has explicit `can_read = true` (returns `total: 0, items: []` immediately if none, without calling the embedding provider).
  - `subject_id`, `tags`, `created_after`, `created_before`, `expires_before`, `archived_at IS NULL`, and `(expires_at IS NULL OR expires_at > now())` are enforced inside both retrieval queries before candidates are ranked or counted.
- **Vector Retrieval:** Generates a query embedding via the configured provider (`EMBEDDING_PROVIDER` / `EMBEDDING_MODEL` / `EMBEDDING_MODEL_VERSION` / `EMBEDDING_DIMENSIONS`) outside any database transaction, restricts `memory_embeddings` strictly to matching `(provider, model, model_version, dimensions)`, sets transaction-local `hnsw.iterative_scan` (`relaxed_order`) and `hnsw.ef_search`, and orders by `<=>` cosine distance up to `HYBRID_SEARCH_VECTOR_CANDIDATES` (default `100`).
- **Lexical Retrieval:** Queries the generated `memories.content_tsv` GIN-indexed column with `websearch_to_tsquery('english', query)` (safely returning 0 lexical hits on punctuation-only or malformed boolean strings), ranks with `ts_rank_cd`, and caps at `HYBRID_SEARCH_LEXICAL_CANDIDATES` (default `100`).
- **Reciprocal Rank Fusion (RRF):** Combines 1-based vector and lexical ranks using `RRF_score(d) = Σ 1 / (k + rank_i(d))` with `k = HYBRID_SEARCH_RRF_K` (default `60`). Ties break deterministically by best constituent rank, newer `created_at`, and descending `memory_id`.
- **Response & `total` Semantics:** Returns `{"query": str, "items": [MemorySearchResultItem, ...], "total": int, "limit": int, "offset": int, "has_more": bool}` where each item includes `memory_id`, `namespace_id`, `subject_id`, `content`, `metadata`, `tags`, `importance_score`, `created_at`, `updated_at`, `expires_at`, and `relevance_score` (never vectors or secrets). `total` is the count of unique memories in the **bounded fused candidate pool** (not an unrestricted full-corpus match count).
- **Error Responses:** `401`, `403`, `404`, `422` (blank/null-byte query or naive filter datetimes), `429`, `503` (embedding provider or storage unavailable), `504` (embedding timeout).
- **Known Limitations:**
  - `total` and pagination (`limit`/`offset`) operate over the bounded fused candidate set (`<= HYBRID_SEARCH_VECTOR_CANDIDATES + HYBRID_SEARCH_LEXICAL_CANDIDATES`), so deep `offset` beyond the candidate pool returns `items: []`.
  - `websearch_to_tsquery('english', ...)` defaults to `AND` between unquoted words unless `OR` is explicitly capitalized; partial lexical misses rely on vector similarity.
  - Because `memory_embeddings` joins `memories` for tenant/subject predicates, extreme post-filter selectivity may require larger `hnsw.ef_search` or future pre-partitioned vector indexes at high multi-million-row scale.

#### Future Archival Handling (Deferred)
The `memories.archived_at` column is reserved for a later batch. All Batch 4 read and update queries filter `archived_at IS NULL` so archived rows are excluded by default and return `404` on single-item `GET`/`PATCH`. Future archival endpoints will set/clear `archived_at` and optionally expose an explicit `include_archived=true` filter without changing default behavior.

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
