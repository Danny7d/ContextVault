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

### Namespaces (`/v1/apps/{application_id}/namespaces`, `/v1/namespaces`, `/v1/namespaces/{namespace_id}`)

Owner-facing endpoints require a valid human session (`cv_session`) and verify ownership of the parent application. Unowned or nonexistent resources return `404 Not Found`.

- `GET /v1/namespaces` (**machine endpoint**, Bearer API key) -> `200 OK` (`AgentNamespaceListResponse`)
  - Lists every namespace the authenticated agent holds any permission on, each annotated with `can_read`/`can_write`/`can_delete`. Agents use this for discovery before minting subject tokens or writing memories.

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

**Pepper rotation:** to rotate `API_KEY_PEPPER` without invalidating existing keys, set the *old* value in `API_KEY_PEPPER_PREVIOUS` while `API_KEY_PEPPER` holds the new value. Verification accepts either pepper during the transition; all newly issued keys are hashed with `API_KEY_PEPPER` only. Once every pre-rotation key is revoked or re-issued, remove `API_KEY_PEPPER_PREVIOUS`.

- `POST /v1/agents/{agent_id}/keys` (CSRF required) -> `201 Created` (`ApiKeyCreateResponse`)
  - Body: `{"name": "prod-worker", "expires_at": "2027-01-01T00:00:00Z" | null}` (`expires_at` must be in the future if set).
  - Returns `api_key` **once** in the response body; it is never stored in plaintext or returned again.
- `GET /v1/agents/{agent_id}/keys` -> `200 OK` (`{"items": [ApiKeyResponse, ...], "total": int}`)
- `GET /v1/keys/{key_id}` -> `200 OK` (`ApiKeyResponse`)
- `DELETE /v1/keys/{key_id}` (CSRF required) -> `200 OK` (`ApiKeyResponse`)
  - Immediately revokes the key (`revoked_at` set to UTC timestamp) while retaining audit linkage.
- `PATCH /v1/keys/{key_id}/mcp-mode` (CSRF required) -> `200 OK` (`ApiKeyResponse`)
  - Body: `{"mcp_mode": "customer" | "developer"}`. Only the human owner of the key's application can change its mode.
  - Every key defaults to `customer`; existing keys are migrated to that mode. `customer` requires an end-user subject token on each `/mcp` request. `developer` permits trusted, server-side MCP use without a subject token.

### Machine Authentication & Introspection

Machine endpoints authenticate exclusively via `Authorization: Bearer cv_live_<prefix>_<secret>` (human session cookies are rejected). Invalid format, unknown prefix, wrong secret, revoked key, expired key, and inactive agent all return a uniform `401 Unauthorized` (`{"detail": "Invalid API key"}`).

Machine responses include fixed-window rate-limit headers (`X-RateLimit-Limit`, `X-RateLimit-Remaining`, `X-RateLimit-Reset`) and return `429 Too Many Requests` with `Retry-After` when `AGENT_RATE_LIMIT_REQUESTS_PER_MINUTE` is exceeded. Authenticated machine requests are logged to `api_usage_logs` without credentials.

- `GET /v1/agents/me` (Bearer API key required) -> `200 OK` (`AgentMeResponse`)
  - Returns `agent_id`, `application_id`, `agent_name`, `api_key_id`, `key_prefix`, and explicit `permissions`.

### Subject Tokens (`/v1/subject-tokens`)

Customer-scoped tokens enable one application API key to serve many independently isolated end users (e.g. a support chatbot's customers).

**Trust model:** ContextVault does **not** authenticate your end users. Your backend must authenticate each customer itself (session, SSO, etc.) and only then request a subject token for the verified identity. Never accept a customer identity from an untrusted frontend and forward it here.

**Two credentials, two jobs:**

| Credential | Authenticates | Scope | Lifetime |
| --- | --- | --- | --- |
| `cv_live_...` API key | Your application backend / agent | All namespaces the agent is permitted on, all subjects | Until revoked/expired |
| Subject token (JWT) | One end user within your app | `subject_id` + explicit `namespace_ids` + `operations` (+ optional shared-memory read) | Short-lived (`SUBJECT_TOKEN_TTL_SECONDS`, default 15 min, max `SUBJECT_TOKEN_MAX_TTL_SECONDS`, default 1 h) |

- The API key **never** leaves your backend and is **never** embedded in a subject token.
- Subject tokens are HS256 JWTs signed with `JWT_SECRET_KEY`, carrying `sub` (subject), `aid`/`agt`/`akid` (application/agent/**API-key** binding), `ns` (namespace IDs), `ops` (`read`/`write`/`delete`), `shared` (include shared memories), `iat`, `exp`, `jti`. They cannot exceed the issuing agent's namespace permissions, are bound to the exact API key that minted them (a token is rejected if presented with any other key — even another valid key of the same agent — or after the issuing key is revoked), and are stateless (no revocation list — keep TTLs short and re-mint per session/operation batch).
- `operations` is optional and defaults to `["read", "write"]` **only when omitted**; an explicitly empty list is rejected with `422`. In `staging`/`production`, `JWT_SECRET_KEY` is mandatory. Production secrets must use the exact 64-character lowercase hex encoding of 32 random bytes; placeholders, development fallback values, other formats, obvious repeated patterns, and reuse across secret settings are rejected at startup. The same rules apply to `SECRET_KEY`, `API_KEY_PEPPER`, and a configured `API_KEY_PEPPER_PREVIOUS`.

#### `POST /v1/subject-tokens`

Requires `Authorization: Bearer cv_live_<prefix>_<secret>` (the application API key). Human session cookies are rejected.

Request body:

```json
{
  "subject_id": "customer_123",
  "namespace_ids": ["3fa85f64-5717-4562-b3fc-2c963f66afa6"],
  "operations": ["read", "write"],
  "include_shared": true,
  "ttl_seconds": 900
}
```

- `subject_id` (required): your verified end-user identifier (non-blank, <= 255 chars, no control characters).
- `namespace_ids` (required, 1–64 unique UUIDs): namespaces the token may touch. Each must belong to the agent's application **and** the agent must hold `can_read` on it, or the request fails (`404` for missing/cross-app namespaces, `403` for missing permissions).
- `operations` (optional): non-empty subset of `["read", "write", "delete"]`; defaults to `["read", "write"]` when the field is omitted. An explicitly empty list (`[]`) is rejected with `422`. Every requested operation must be permitted by the agent on **every** requested namespace (`403` otherwise).
- `include_shared` (optional, default `false`): when `true`, the token may also **read** shared memories (`subject_id IS NULL`) inside the authorized namespaces. Shared memories are never writable or deletable through a subject token.
- `ttl_seconds` (optional): token lifetime; defaults to `SUBJECT_TOKEN_TTL_SECONDS` and must not exceed `SUBJECT_TOKEN_MAX_TTL_SECONDS`.

Response `201 Created`:

```json
{
  "subject_token": "eyJhbGciOiJIUzI1NiIs...",
  "token_type": "Bearer",
  "subject_id": "customer_123",
  "application_id": "uuid",
  "agent_id": "uuid",
  "api_key_id": "uuid",
  "namespace_ids": ["3fa85f64-5717-4562-b3fc-2c963f66afa6"],
  "operations": ["read", "write"],
  "include_shared": true,
  "issued_at": "2026-12-09T00:00:00Z",
  "expires_at": "2026-12-09T00:15:00Z",
  "expires_in": 900
}
```

Error responses: `401` (bad API key), `403` (namespace/operation beyond agent permissions), `404` (namespace missing or in another application), `422` (invalid subject/operations/TTL/empty namespace list).

### Memories (`/v1/memories`)

Machine data-plane endpoints authenticate exclusively via `Authorization: Bearer cv_live_<prefix>_<secret>` (`CurrentAgent`). Human session cookies are rejected (`401 Unauthorized`).

Every operation enforces:
1. Valid, non-revoked, non-expired API key and `agent.is_active = true`.
2. Namespace belongs to `agent.application_id` (cross-application namespaces/memories return `404 Not Found` to prevent cross-tenant enumeration).
3. Explicit `agent_namespace_permissions` grant for the operation (`can_read`, `can_write`, or `can_delete`; missing grants return `403 Forbidden`).

#### Optional customer scoping: `X-Subject-Token`

All `/v1/memories` endpoints accept an optional `X-Subject-Token` header carrying a subject token minted via `POST /v1/subject-tokens`. When `REQUIRE_SUBJECT_TOKEN=true` (default `false`), the header is **mandatory**: a missing token returns `401`, and a present-but-blank/whitespace-only header is always rejected with `401` in either mode — it never falls back to legacy access. **`ENVIRONMENT=production` refuses to start unless `REQUIRE_SUBJECT_TOKEN=true`**, so production can never run with unrestricted API-key-only memory access by accident. When present, authorization is the **intersection** of the API key's agent permissions and the token's verified claims:

- `subject_id` is always derived from the token (`sub` claim); request-body, query-param, or header-supplied subject identities are never trusted. A `subject_id` filter/body field that differs from the token subject returns `403 Forbidden`.
- Only namespaces listed in the token's `ns` claim are accessible; other namespaces behave as `404`/`403` per operation.
- Only operations in the token's `ops` claim are permitted (`403` otherwise).
- Reads (list, search, get) return memories where `subject_id` equals the token subject — plus shared memories (`subject_id IS NULL`) **only** when the token was minted with `include_shared: true`. Writes always stamp the token's subject; updates/deletes apply only to that subject's own memories (shared memories return `404`).
- Cross-subject direct operations (`GET`/`PATCH`/`DELETE` by ID, list, search) return `404 Not Found` so another customer's memory existence is never disclosed.
- Invalid, expired, forged, or foreign-agent/application/API-key tokens return `401 Unauthorized` (`{"detail": "Invalid subject token"}`); a missing token under `REQUIRE_SUBJECT_TOKEN=true` returns `401` (`{"detail": "Subject token required"}`).
- `Idempotency-Key` fingerprints are bound to the authenticated subject: the same key + payload under a different subject token returns `409 Conflict` rather than replaying another customer's memory.

When the header is absent, requests run in **trusted-backend mode**: the API key alone authorizes the operation and `subject_id` remains an optional caller-supplied filter, exactly as before. This mode is intended for your backend's own administrative workflows — it must never be exposed to end users, since it can see every subject's memories (and can mint subject tokens for any subject anyway).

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
  "updated_at": "2026-12-05T00:00:00Z",
  "deduplicated": false
}
```

`deduplicated` is `true` only on a `POST /v1/memories` response that matched an existing near-duplicate (see write-time deduplication below); it is always `false` on reads.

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
  - `subject_id`: optional, non-blank after strip, max `255` chars, no control characters. When `X-Subject-Token` is present this field is ignored in favor of the token subject and must match it if supplied.
  - `metadata`: JSON object (`dict`), keys non-empty <= 128 chars, serialized UTF-8 size <= 16,384 bytes, finite JSON values only.
  - `tags`: list of non-blank strings, deduplicated preserving order, max `32` tags, each <= `64` chars.
  - `importance_score`: finite float in `[0.0, 1.0]` (default `0.5`).
  - `expires_at`: optional timezone-aware timestamp strictly in the future (normalized to UTC).
- **Write-time deduplication:** after embedding, the service checks cosine similarity against active memories in the same `(application_id, namespace_id, subject scope)` bucket. When the closest match is at or above `MEMORY_DEDUPE_SIMILARITY` (default `0.95`; `0` disables), no new row is inserted — the existing memory is returned with `deduplicated: true` in the response (HTTP `201`). Dedupe never crosses subject scopes: shared (`subject_id IS NULL`) and subject-tagged memories are different audiences.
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

#### Migration & Example Integration Flow

Existing API-key-only integrations keep working unchanged (trusted-backend mode). To serve end users securely:

1. Keep your `cv_live_` API key server-side only — never ship it to browsers or mobile apps.
2. Authenticate your customer (your own session/SSO).
3. `POST /v1/subject-tokens` with the API key and the verified `subject_id` (+ the namespaces and operations that customer needs; add `include_shared: true` if the agent should also read shared memories like policies/docs).
4. Call `/v1/memories*` with `Authorization: Bearer <api-key>` **and** `X-Subject-Token: <subject_token>`.
5. Re-mint tokens as needed; they expire after `ttl_seconds`/`SUBJECT_TOKEN_TTL_SECONDS` (default 15 minutes). There is no refresh token — request a new one per customer session or operation batch.

```bash
# 1. Mint a customer-scoped token (backend only)
curl -X POST https://api.contextvault.dev/v1/subject-tokens \
  -H "Authorization: Bearer cv_live_0123abcd_<secret>" \
  -H "Content-Type: application/json" \
  -d '{"subject_id":"customer_123","namespace_ids":["<ns-uuid>"],"include_shared":true}'

# 2. Create a private memory for that customer
curl -X POST https://api.contextvault.dev/v1/memories \
  -H "Authorization: Bearer cv_live_0123abcd_<secret>" \
  -H "X-Subject-Token: <subject_token>" \
  -H "Content-Type: application/json" \
  -d '{"namespace_id":"<ns-uuid>","content":"Customer prefers email contact."}'

# 3. Search only that customer's memories (+ authorized shared memories)
curl -X POST https://api.contextvault.dev/v1/memories/search \
  -H "Authorization: Bearer cv_live_0123abcd_<secret>" \
  -H "X-Subject-Token: <subject_token>" \
  -H "Content-Type: application/json" \
  -d '{"query":"contact preferences","namespace_id":"<ns-uuid>"}'
```

## MCP (`/mcp`)

ContextVault exposes an MCP Streamable HTTP server at `/mcp` in the existing FastAPI process. It uses the existing PostgreSQL database and memory/project services. The route is disabled until `MCP_PUBLIC_URL` is configured to the canonical HTTPS URL ending in `/mcp` (for example `https://api.example.com/mcp`). Configure DNS and TLS before enabling an integration. This exact URL is also the required OAuth JWT audience. `/mcp` supports the existing OAuth integration path and direct ContextVault API key authentication.

**OAuth integration path (unchanged):** MCP is a resource server, not an OAuth authorization server. Register the MCP client with the chosen external identity provider and use that provider's OAuth 2.1/OIDC authorization flow to obtain an **access token** for the exact ContextVault MCP audience and configured scopes. Configure the provider to issue a signed JWT with `iss`, `sub`, `aud`, and `exp` claims. ContextVault accepts RS256 or ES256, verifies the signature and claims, and checks the configured scopes on every request. The MCP client sends the resulting token as `Authorization: Bearer <access token>`; do not send an ID token. ContextVault fetches signing keys only from the integration's configured HTTPS JWKS URL and rejects redirects and private/link-local destinations. JWKS documents are cached for five minutes; after a provider removes a key, a token signed by that key may remain verifiable for up to five minutes. An unknown `kid` triggers an immediate refresh.

An application owner creates an integration through `POST /v1/apps/{application_id}/mcp-integrations` using the normal owner session and CSRF protection. Supply the selected `agent_id`, `api_key_id`, an explicit namespace allowlist, exact issuer and public JWKS URL, the exact `MCP_PUBLIC_URL` audience, and one or more required scopes. ContextVault stores the API key association by ID only; the API key itself is never sent to the MCP client. Integration namespace access is intersected with the agent's current namespace permissions on each tool call. Deleting an integration disables it.

By default, identity is derived from the verified `(issuer, subject)` pair. For issuers whose subject identifiers are only unique inside a tenant, set `subject_mapping` to `issuer_tenant_subject` and configure `tenant_claim`; that value is read only from the verified JWT and a missing or invalid value rejects authentication. Stable subject IDs are one-way ContextVault identifiers. MCP tools do not accept a `subject_id`, tenant ID, agent ID, application ID, API key, or shared-memory switch from the client. Personal memories are always subject-scoped. Shared-memory reads are off by default, enabled only by the owner-controlled integration policy, and remain read-only; current agent namespace read permission is still required.

**Direct API key path:** Send `Authorization: Bearer <ContextVault API key>` to `/mcp`; an OAuth/Auth0 integration is not required. The key's namespace access comes from the agent's current `agent_namespace_permissions`, and key validity, owner/agent status, and per-agent rate limits are checked on requests and tool calls.

- `customer` mode is the default for new keys and all existing keys. Every request must also include `X-Subject-Token`, minted by `POST /v1/subject-tokens` using the same API key. Missing, invalid, expired, or differently bound tokens are rejected; there is no fallback to key-wide access. Memory access is the intersection of agent permissions and token namespaces/operations. Shared memories are never visible on this API-key path, even if the token requests shared access. All project tools are blocked.
- `developer` mode is for trusted server-side developer agents. Without `X-Subject-Token`, memory operations use the agent's permitted namespaces as a **shared namespace scope**: reads see all memories in those namespaces and new memories are written with `subject_id NULL` (shared) plus `created_by_agent_id` recording authorship — so multiple developer agents in one namespace share memory instead of being siloed per agent. Project tools are available. If a subject token is supplied, it must be valid and it restricts memory access just like customer mode; shared memories and all project tools remain unavailable for that request.
- Change mode with `PATCH /v1/keys/{key_id}/mcp-mode` using the owner's human session and CSRF token. Only the owning human user can change it. Keep developer keys on trusted servers; do not expose them to customer-facing apps.

Tools available through `tools/list` are `create_memory`, `search_memories`, `get_memory`, `update_memory`, `delete_memory`, `create_project`, `get_or_create_project`, `session_briefing`, `list_projects`, `get_project_context`, `update_project_state`, and `append_project_event`. Memory create/update require current namespace write permission; delete requires delete permission; get/search require read permission. Search uses existing hybrid retrieval with subject and namespace filtering. Project context is shared through an authorized project namespace only for OAuth integrations and developer keys without a subject token; it is not scoped to a customer's personal memory subject and does not include conversation transcripts. Customer-mode keys and any API-key request with a subject token cannot use project tools. `create_project` is restricted to developer-mode API keys without a subject token — OAuth integrations cannot create projects because their namespace allowlist is fixed at integration setup; the creating agent automatically receives read/write permission on the new project's namespace. Project state updates and event appends require write permission. State updates require `expected_version`; context includes at most ten recent events. Project event actor identity is assigned by ContextVault, and system event types cannot be supplied by an agent. MCP uses stateless Streamable HTTP exchanges, authenticates each exchange, and does not let an authenticated session be reused by a different principal. Existing REST memory authentication and behavior are unchanged.

Example client connection:

```text
Transport: Streamable HTTP
URL: https://api.example.com/mcp
Authorization: Bearer <OAuth access token or ContextVault API key>
X-Subject-Token: <required for customer keys; optional for developer keys>
```

Keep `API_KEY_PEPPER` and all other ContextVault secrets server-side. Revoke keys through the existing control-plane endpoints; MCP checks their active state during authentication and tool execution. Configure the existing per-agent rate limit for MCP traffic as well. MCP returns `401` for missing or invalid credentials, `403` for missing required OAuth scopes, `429` for rate limits, and sanitized tool errors for authorization and validation failures.

**Security responsibilities of the integrating application:** verify customer identity before minting subject tokens; use the minimum `namespace_ids` and `operations`; keep TTLs short; never log or expose subject tokens or API keys; treat developer-mode keys as full-trust credentials. Customer-mode requests must send the token on every Streamable HTTP exchange.

#### Connecting an MCP client (quickstart)

This checklist connects an agent (Devin, Claude, a custom client, etc.) to `/mcp` with a direct API key. All steps use the control plane; no OAuth provider is required.

1. **Create an agent** in your application, or reuse an existing one.
2. **Grant namespace permissions.** On the agent page, check Read/Write/Delete for each namespace the agent may access and click **Save permissions**. Permissions are intersected with the key's access on every call — unsaved checkbox changes do nothing, and a key with no permissions gets `Namespace is not authorized` on every tool call.
3. **Issue an API key** on the same page. Copy the raw `cv_live_…` key immediately — it is shown once and never stored.
4. **Choose the MCP mode** for that key:
   - **Control plane UI:** each key row has an "MCP mode" selector (`customer`/`developer`) with a confirmation dialog.
   - **API:** `PATCH /v1/keys/{key_id}/mcp-mode` with body `{"mcp_mode": "developer"}` using your owner session cookie and `X-CSRF-Token` header (the token is returned by `GET /v1/auth/me`; it must match the `cv_csrf` cookie).
   - `customer` (default): every `/mcp` request must also carry `X-Subject-Token`. Use for customer-facing agents.
   - `developer`: trusted server-side agents only — no subject token needed, project tools enabled, memories shared at namespace scope (`subject_id NULL`, authorship via `created_by_agent_id`).
5. **Configure the client** with transport **Streamable HTTP**:

   ```text
   URL:             https://<your-backend-host>/mcp
   Authorization:   Bearer cv_live_<id>_<secret>
   X-Subject-Token: <only for customer-mode keys>
   ```

   The URL must exactly match the deployment's `MCP_PUBLIC_URL` (scheme, host, and `/mcp` path). Example for Devin CLI:

   ```bash
   devin mcp add -s local contextvault https://<your-backend-host>/mcp
   # then add to .devin/mcp_config.local.json:
   # "headers": { "Authorization": "Bearer cv_live_…" }
   ```

6. **Verify** with `tools/list` — expect `create_memory`, `search_memories`, `get_memory`, `update_memory`, `delete_memory`, `create_project`, `get_or_create_project`, `session_briefing`, and (for OAuth integrations and developer keys) the project tools `list_projects`, `get_project_context`, `update_project_state`, `append_project_event`.

For session lifecycle (briefing at start, transcript capture at end) see `docs/agent-integrations.md` — the `cv` CLI and agent hooks cover agents without MCP.

**Troubleshooting:**

| Symptom | Cause |
| --- | --- |
| `401 invalid_token` on `/mcp` | Missing/invalid API key, key revoked or expired, or a `customer`-mode key called without `X-Subject-Token`. Check the key's `mcp_mode`. |
| `403` / tool errors about namespaces | Agent lacks Read/Write/Delete permission on the namespace, or permissions were changed but not saved. |
| `404`/route disabled | `MCP_PUBLIC_URL` is unset on the backend, or the client URL doesn't match it exactly. |
| REST works but `/mcp` fails | REST uses key-only auth; `/mcp` additionally enforces `mcp_mode` and subject-token rules. |

#### Future Archival Handling (Deferred)
The `memories.archived_at` column is reserved for a later batch. All Batch 4 read and update queries filter `archived_at IS NULL` so archived rows are excluded by default and return `404` on single-item `GET`/`PATCH`. Future archival endpoints will set/clear `archived_at` and optionally expose an explicit `include_archived=true` filter without changing default behavior.

### Session briefing (`/v1/session`)

One-call session start for agents and CLI tooling (`cv briefing`, `cv hook session-start`).

- `GET /v1/session/briefing` (Bearer API key + `X-Subject-Token` when `REQUIRE_SUBJECT_TOKEN=true`) -> `200 OK` (`SessionBriefingResponse`)
  - Query params: `project_ref` (optional; resolves a project by UUID, `external_ref`, `slug`, or `name` — same resolution order as `POST /v1/projects/ensure`), `q` (optional; ranks memories by hybrid search instead of recency), `memory_limit` (1–25, default 5).
  - Returns `project` (`ProjectContextResponse`: project + state + up to 10 recent events) when `project_ref` resolves, plus `memories` drawn from the project's namespace — or across all readable namespaces when no project is given.
  - `404` unknown project ref, `403` without read permission, `422` invalid params.

### Projects (`/v1/projects`)

Project Context lets multiple agents collaborate on the same software project with continuity. A **project** belongs to one application and owns a **dedicated namespace** created atomically with it — all access is authorized through the existing `agent_namespace_permissions` on that namespace (`can_read`/`can_write`/`can_delete`). There is no separate project authorization model and no client-supplied ownership fields are trusted.

Projects carry two stable cross-agent identifiers besides `id`:

- `slug` — lowercase alphanumeric words separated by hyphens, unique per application (auto-derived from `name` when omitted).
- `external_ref` — optional free-form stable reference (max 512 chars), unique per application when set. Intended for the normalized git origin URL (e.g. `https://github.com/org/repo`), so every agent working in the same repository converges on the same project.

- `POST /v1/projects` (Bearer API key) -> `201 Created` (`ProjectResponse`)
  - Body: `{"name": "Checkout Refactor", "slug": "checkout-refactor", "external_ref": "https://github.com/org/repo", "description": "...", "status": "active"}` (`status`: `active` | `on_hold` | `completed` | `archived`; `slug`/`external_ref` optional).
  - Creates the namespace (`project-<slug>`), project, initial empty state (version 1), and a `project_created` event in **one transaction**. Any active agent in the application may create a project; a duplicate name/slug/external_ref in the same application returns `409 Conflict`.
- `POST /v1/projects/ensure` (Bearer API key) -> `200 OK` (`EnsureProjectResponse`: `{"project": ProjectResponse, "created": bool}`)
  - Same body as `POST /v1/projects`. **Get-or-create**: resolves an existing project by `external_ref`, then `slug`, then `name`; creates only when nothing matches. On a name match with a null `external_ref`, the supplied ref is adopted. This is the recommended entry point for agents — it is idempotent and safe to call every session.
- `GET /v1/projects` -> `200 OK` (`ProjectListResponse`) — only projects whose namespace the agent can `read`.
- `GET /v1/projects/{project_id}` -> `200 OK` (`ProjectResponse`, includes `state_version`). `404` cross-application, `403` without `can_read`.
- `PATCH /v1/projects/{project_id}` -> `200 OK` — update `name`/`slug`/`external_ref`/`description`/`status` (`can_write`); appends a `project_updated` event.
- `GET /v1/projects/{project_id}/state` -> `200 OK` (`ProjectStateResponse`) — structured state: `objective`, `technology_stack`, `decisions[{title, details}]`, `completed_work`, `work_in_progress`, `outstanding_tasks`, `blockers`, `next_actions`, plus `version`.
- `PUT /v1/projects/{project_id}/state` -> `200 OK` — **full-state replacement** (`can_write`). Body is the complete state document plus required `expected_version`; a stale version returns `409 Conflict` (optimistic concurrency, row-locked). Success increments `version` and appends a `state_updated` event in the same transaction — state and history can never diverge.
- `GET /v1/projects/{project_id}/events` -> `200 OK` (`ProjectEventListResponse`) — append-only history, newest first; optional `?event_type=` filter (`project_created`, `project_updated`, `state_updated`, `decision_recorded`, `task_started`, `task_completed`, `blocker_discovered`, `architecture_changed`, `note_added`), `limit`/`offset` pagination.
- `POST /v1/projects/{project_id}/events` -> `201 Created` (`ProjectEventResponse`) — append an agent event (`can_write`). `event_type` is restricted to agent-authored types (system types `project_created`/`project_updated`/`state_updated` cannot be forged → `422`); `payload` is a bounded JSON object, optional `summary`. `actor_agent_id` is always server-derived.
- `GET /v1/projects/{project_id}/context` -> `200 OK` (`ProjectContextResponse`) — compact handoff for a new agent: `project` + current `state` + `recent_events` (default 10, `?events_limit=` max 50) + `total_events`. The full history is **never** returned here — page `/events` for older entries.

Projects can also be managed from the control plane (owner session + CSRF):

- `GET /v1/apps/{application_id}/projects` — list all projects in an owned application.
- `POST /v1/apps/{application_id}/projects` — create a project (dedicated namespace, initial state, and `project_created` event atomically). Body: `{"name": "...", "description": "...", "status": "active"}`. No agent is granted access automatically — assign permissions on the project's namespace afterwards. The control-plane UI exposes both operations on the application page.

```bash
# 1. Create a project (dedicated namespace is created automatically)
curl -X POST https://api.contextvault.dev/v1/projects \
  -H "Authorization: Bearer cv_live_0123abcd_<secret>" \
  -H "Content-Type: application/json" \
  -d '{"name":"Checkout Refactor","description":"Q1 initiative"}'

# 2. Grant the collaborating agents read/write on the project's namespace
#    (control plane: PUT /v1/agents/{agent_id}/namespaces/{namespace_id}/permissions)

# 3. Agent A records decisions and updates state (expected_version required)
curl -X PUT https://api.contextvault.dev/v1/projects/<project_id>/state \
  -H "Authorization: Bearer cv_live_0123abcd_<secret>" \
  -H "Content-Type: application/json" \
  -d '{"expected_version":1,"objective":"Ship checkout v2","technology_stack":["fastapi","postgres"],"decisions":[{"title":"Use structured project state"}],"outstanding_tasks":["Implement endpoints"]}'

# 4. Agent B fetches compact context instead of the whole history
curl https://api.contextvault.dev/v1/projects/<project_id>/context \
  -H "Authorization: Bearer cv_live_0123abcd_<secret>"
```

**Security notes:** project rows carry `application_id`/`namespace_id` but clients never supply them — they are derived from the authenticated agent and the project's own namespace. Permission checks run per request, so revoking `can_read`/`can_write` on the namespace takes effect immediately. Events are append-only: no update or delete endpoints exist.

## Production Deployment Arrangement

### Required environment configuration

- `ENVIRONMENT` has **no default** — it must be set explicitly (`development`, `test`, `staging`, or `production`). An omitted value fails startup, so a deployment cannot silently fall back to development mode and its relaxed defaults.
- `ENVIRONMENT=production` additionally **requires**:
  - `REQUIRE_SUBJECT_TOKEN=true` — production never runs with unrestricted API-key-only memory access.
  - `SECRET_KEY`, `JWT_SECRET_KEY`, and `API_KEY_PEPPER` — each a distinct 64-character lowercase hex encoding of 32 bytes generated by a CSPRNG. Generate each separately with `openssl rand -hex 32` (or `python -c "import secrets; print(secrets.token_hex(32))"`) and store them in your deployment secret manager. Production rejects other formats, placeholders, development fallbacks, obvious repeated patterns, and reused values. Format validation cannot prove that a value came from a CSPRNG; securely generating and managing the values remains an operator responsibility. A configured `API_KEY_PEPPER_PREVIOUS` must meet the same format and distinctness requirements.
  - `DEBUG=false`, no `*` in `CORS_ORIGINS`, and secure session cookies.
- `staging` may explicitly run `REQUIRE_SUBJECT_TOKEN=false` for trusted-backend testing, but should still set real secrets.
- Development/test keep convenient fallbacks: unset secrets use documented dev-only values that are rejected in production.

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
