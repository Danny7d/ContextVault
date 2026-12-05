# ContextVault Architecture Decision Log

## ADR-001: Modular Monolith Architecture
- **Status:** Accepted
- **Context:** ContextVault needs a dashboard control plane, an agent data plane, relational metadata, and vector search.
- **Decision:** Build a modular monolith (`frontend/` Next.js + `backend/` FastAPI + PostgreSQL/`pgvector`). Avoid microservices and defer Redis/background workers until genuinely needed.
- **Trade-offs:** Simple deployment, single-transaction consistency across metadata and vectors, easy local development; vertical scaling first before introducing queue infrastructure.

## ADR-002: Fixed MVP Embedding Model & Dimension (`text-embedding-3-small`, 1536)
- **Status:** Accepted
- **Context:** `pgvector` HNSW indexes require fixed vector dimensions (`vector(N)`) and cap standard `vector` indexing at 2,000 dimensions. A `vector(1536)` column cannot store arbitrary dimensions from different models.
- **Decision:** For MVP, standardize on **OpenAI `text-embedding-3-small` at `1536` dimensions** (`model_version = "1"`), stored in `memory_embeddings.embedding vector(1536)` with an HNSW cosine index (`vector_cosine_ops`).
- **Trade-offs:**
  - *Pros:* Fits cleanly under the 2,000-dimension `pgvector` HNSW limit without `halfvec`, ~6 KB per vector (half the storage/RAM of 3,072-dim models), strong retrieval quality for short/medium memory chunks, and predictable cost.
  - *Cons:* All MVP embeddings share a single 1,536-dim vector space; models like 768-dim or 3,072-dim cannot be mixed into the same HNSW index without dimension reduction (e.g., Matryoshka truncation to 1,536) or schema evolution.
- **Migration Path for Additional Dimensions Later:**
  1. Store future models in dimension-specific columns/tables (e.g., `memory_embeddings_768`, `memory_embeddings_3072_halfvec`), **or**
  2. Use an untyped `vector` column with partial expression HNSW indexes per `(provider, model, model_version, dimensions)`, e.g. `CREATE INDEX ... ON memory_embeddings USING hnsw ((embedding::vector(768)) vector_cosine_ops) WHERE dimensions = 768 AND model = '...'`.

## ADR-003: Model-Aware Embedding Uniqueness & Versioning
- **Status:** Accepted
- **Context:** Different providers can serve identically named models, and model snapshots/versions produce incompatible vector spaces.
- **Decision:** Enforce uniqueness on `(memory_id, provider, model, model_version)` in `memory_embeddings` and record `dimensions` on each row. Queries must filter by `(provider, model, model_version)` before computing similarity.

## ADR-004: Composite Foreign Keys for Multi-Tenant Integrity
- **Status:** Accepted
- **Context:** Simple foreign keys on join tables allow application bugs to link an Agent from Application A to a Namespace in Application B.
- **Decision:** Enforce composite foreign keys `(agent_id, application_id)` and `(namespace_id, application_id)` in `agent_namespace_permissions`, `api_keys`, and `memories`.

## ADR-005: First-Class `subject_id` on Memories
- **Status:** Accepted
- **Context:** The customer-support demonstration requires isolating memories per end-customer across conversations without creating a separate namespace per customer.
- **Decision:** Include an indexed nullable `subject_id` column on `memories` alongside `namespace_id` and `metadata` (`JSONB`).

## ADR-006: Synchronous Embedding Generation with Explicit Timeouts & Rollback
- **Status:** Accepted
- **Context:** Memory ingestion must not report success when embedding generation fails, nor hang indefinitely on external provider calls.
- **Decision:** Perform synchronous embedding generation during ingestion with explicit HTTP timeouts (`connect=5.0s`, `read=15.0s` configurable). Wrap memory persistence and embedding creation so any embedding timeout, provider error, or database error rolls back the transaction and prevents orphaned unindexed memories.

## ADR-007: Idempotency Key Semantics
- **Status:** Accepted
- **Context:** Network retries on memory ingestion must be safe without colliding with semantic duplicate detection or leaking stale responses.
- **Decision:** Scope `idempotency_keys` to `(agent_id, idempotency_key)` with `request_hash` (SHA-256 of canonical method, path, and body), `status` (`in_progress` | `completed`), `status_code`, `response_body`, and `expires_at` (e.g. 24h TTL):
  - **Conflicting request hash:** Same `(agent_id, idempotency_key)` with a different `request_hash` returns `409 Conflict`.
  - **Concurrent in-flight requests:** Atomically claim the key via PostgreSQL `INSERT ... ON CONFLICT (agent_id, idempotency_key) DO UPDATE ... WHERE expires_at <= now() RETURNING id` with `status = 'in_progress'` and a short-lived 5-minute lease; a concurrent request hitting an active `in_progress` key returns `409 Conflict` (`Retry-After: 1`) so duplicate embeddings are never generated. Failed attempts roll back and delete the `in_progress` lock so safe retries succeed, and completed responses extend `expires_at` to `IDEMPOTENCY_TTL_HOURS` (default `24h`).
  - **Expired keys:** Rows with `expires_at <= now()` are treated as expired—replaced atomically on reuse and purged periodically.

## ADR-008: Opaque Server-Side Human Sessions, Argon2id, and Session-Bound CSRF
- **Status:** Accepted
- **Context:** The Control Plane needs human authentication and session management resistant to XSS token theft, CSRF, and stale-token replay after logout or account deactivation, without introducing Redis or stateless JWT revocation gaps.
- **Decision:**
  - Hash user passwords with **Argon2id** (`argon2-cffi`, `Type.ID`) off the FastAPI asyncio event loop (`asyncio.to_thread`), with dummy verification on unknown emails to equalize timing.
  - Issue 256-bit cryptographically random opaque session tokens (`secrets.token_urlsafe(32)`), store only their SHA-256 hex digest (`token_hash`) in PostgreSQL `user_sessions`, and deliver the token via an `HttpOnly` cookie (`cv_session`).
  - Protect cookie-authenticated state-changing endpoints (`POST`, `PUT`, `PATCH`, `DELETE`) with explicit `Origin`/Referer validation and a session-bound double-submit CSRF token (`cv_csrf` cookie + `X-CSRF-Token` header verified against `user_sessions.csrf_token_hash`).
  - Keep `csrf_token` in frontend JS memory only (rehydrated via `GET /v1/auth/me`), never storing session tokens or secrets in `localStorage` or `sessionStorage`.
- **Trade-offs:**
  - *Pros:* Immediate server-side revocation on logout or `is_active = false`, zero token exposure to XSS scripts, and single-database simplicity.
  - *Cons:* Each authenticated control-plane request performs one indexed PostgreSQL lookup by `token_hash` (with throttled `last_used_at` writes controlled by `SESSION_LAST_USED_TOUCH_SECONDS`).

## ADR-009: Control-Plane Application Ownership & Uniform Not-Found Responses
- **Status:** Accepted
- **Context:** Multi-tenant isolation requires ensuring human users can inspect and mutate only their own applications without leaking whether arbitrary application UUIDs exist for other users.
- **Decision:** Derive `user_id` strictly from the authenticated server-side session in `/v1/apps` routes, ignore any client-supplied `user_id`, filter every lookup/mutation by `(id, user_id)`, and return `404 Not Found` uniformly for both nonexistent and unowned `application_id` values.
- **Trade-offs:** Slight loss of diagnostic distinction for unauthorized UUID probes in exchange for preventing cross-tenant resource enumeration.

## ADR-010: Machine API Keys with Non-Secret Prefix Identification and Peppered HMAC-SHA256 Verification
- **Status:** Accepted
- **Context:** Machine agents need long-lived revocable credentials that can be verified quickly on every data-plane request without storing raw secrets or enabling offline rainbow-table attacks if database digests leak.
- **Decision:**
  - Generate credentials with `secrets.token_hex(4)` (`cv_live_<8-hex>` non-secret `key_prefix`) plus `secrets.token_urlsafe(32)` (256 bits of secret entropy): `cv_live_<key_id>_<secret>`.
  - Store only `HMAC-SHA256(API_KEY_PEPPER, raw_api_key)` in `api_keys.key_hash` (with `API_KEY_PEPPER` mandatory and non-placeholder in `production`, and required in `staging`).
  - Authenticate strictly via `Authorization: Bearer <key>`: validate format, query candidates by `key_prefix` (never by raw credential), run `hmac.compare_digest` (with a dummy HMAC check on format/prefix miss to equalize timing), reject revoked, expired, or inactive-agent credentials with an identical `401 Invalid API key` response, and throttle `last_used_at` updates via `API_KEY_LAST_USED_TOUCH_SECONDS`.
  - Keep human cookie/CSRF authentication and machine Bearer authentication completely separate.
- **Trade-offs:**
  - *Pros:* Indexed O(1) prefix lookup, resistance to database-dump brute-force via server-side `API_KEY_PEPPER`, immediate revocation, and constant-time verification.
  - *Cons:* Rotating `API_KEY_PEPPER` invalidates existing keys unless dual-pepper verification is added later.

## ADR-011: Default-Deny Agent-to-Namespace Permissions & Composite Tenant Boundaries
- **Status:** Accepted
- **Context:** An AI agent within an Application must not implicitly access all Namespaces in that Application, and bugs must not be able to link an Agent from Application A to a Namespace in Application B.
- **Decision:**
  - New agents start with zero namespace permissions.
  - Permission upserts (`PUT /v1/agents/{agent_id}/namespaces/{namespace_id}/permissions`) default `can_read`, `can_write`, and `can_delete` to `false`, replacing the full flag tuple atomically (`INSERT ... ON CONFLICT DO UPDATE`) so omitted flags never retain or grant prior privileges.
  - Service-layer authorization (`authorize_namespace_access`) checks `agent.is_active`, `agent.application_id == namespace.application_id`, and the explicit operation flag (`read` / `write` / `delete`), backed by composite foreign keys `(agent_id, application_id)` and `(namespace_id, application_id)` in PostgreSQL.
- **Trade-offs:** Explicit per-namespace assignment adds setup steps for multi-namespace agents, in exchange for strict least-privilege isolation.

## ADR-012: Atomic PostgreSQL Fixed-Window Rate Limiting & Usage Logging (No Redis for MVP)
- **Status:** Accepted
- **Context:** Machine endpoints need usage telemetry (`api_usage_logs`) and per-agent rate limiting resistant to concurrent race conditions, without prematurely introducing Redis infrastructure (ADR-001).
- **Decision:**
  - Record machine requests (`application_id`, `agent_id`, `api_key_id`, `method`, `path`, `status_code`, `latency_ms`, `created_at`) in an independent short-lived transaction via HTTP middleware, never logging `Authorization` headers, API keys, passwords, or session tokens.
  - Enforce per-agent 60-second fixed-window rate limits (`AGENT_RATE_LIMIT_REQUESTS_PER_MINUTE`) using atomic PostgreSQL `INSERT INTO agent_rate_limit_windows ... ON CONFLICT (agent_id, window_start) DO UPDATE SET request_count = LEAST(request_count + 1, limit + 1) RETURNING request_count`.
  - Return `X-RateLimit-Limit`, `X-RateLimit-Remaining`, `X-RateLimit-Reset`, and `Retry-After` (with HTTP `429`) when exceeded.
- **Trade-offs:**
  - *Pros:* Zero extra infrastructure, row-lock atomicity under concurrent requests, and consistent single-database operations.
  - *Cons:* Adds one fast upsert per machine request and accumulates historical window rows in `agent_rate_limit_windows` until periodic pruning or a future Redis migration is needed at high scale.

## ADR-013: Synchronous Memory Lifecycle, Row-Locked Updates, Hard Delete MVP, and Deferred Archival
- **Status:** Accepted
- **Context:** `PATCH /v1/memories/{memory_id}` can modify metadata-only fields or `content` (which requires re-embedding) under concurrent agent writes, while `DELETE /v1/memories/{memory_id}` needs clear MVP semantics without prematurely implementing archival workflows.
- **Decision:**
  - Add a monotonic `version` integer column (`server_default=1`) on `memories` to support optional client `expected_version` optimistic concurrency checks (`409 Conflict` on mismatch).
  - Compute external embeddings *before* acquiring PostgreSQL `SELECT ... FOR UPDATE` row locks (with `populate_existing=True`) so database connections are not held open across network I/O, while serializing concurrent mutations cleanly and keeping `content` and `memory_embeddings` strictly synchronized.
  - Use hard deletion (`204 No Content`) with `ON DELETE CASCADE` to `memory_embeddings` for `DELETE /v1/memories/{memory_id}` in MVP.
  - Reserve `memories.archived_at` for a future archival batch: all normal read/update queries already enforce `archived_at IS NULL`, and future archival/restoration endpoints will operate via explicit flags rather than altering default read visibility.

## ADR-014: Hybrid Memory Retrieval via Bounded pgvector + PostgreSQL FTS and Reciprocal Rank Fusion
- **Status:** Accepted
- **Context:** Semantic-only vector retrieval misses exact identifiers/keywords, while lexical-only search misses paraphrases. Raw cosine distances (`<=>`) and PostgreSQL `ts_rank_cd` scores inhabit incompatible scales and cannot be meaningfully summed directly.
- **Decision:**
  - Implement `POST /v1/memories/search` as a two-leg bounded database retrieval fused in Python using **Reciprocal Rank Fusion (`RRF_score(d) = Σ 1 / (k + rank_i(d))`, `k = 60`)** with deterministic tie-breaking `(relevance_score DESC, best_rank ASC, created_at DESC, memory_id DESC)`.
  - Generate the query embedding outside any database transaction, then run:
    1. **Vector leg:** Join `memory_embeddings` and `memories` filtered by `(provider, model, model_version, dimensions)` compatibility plus tenant/namespace/subject/expiry/archive predicates, ordering purely by `embedding <=> query_vector` (`LIMIT HYBRID_SEARCH_VECTOR_CANDIDATES`, default `100`) so PostgreSQL's planner can use `ix_memory_embeddings_embedding_hnsw`, with transaction-local `hnsw.iterative_scan = relaxed_order` (`pgvector 0.8+`) and `hnsw.ef_search >= candidate_limit` to mitigate post-filter recall loss.
    2. **Lexical leg:** Query `memories.content_tsv` (`ix_memories_content_tsv` GIN index) via `websearch_to_tsquery('english', query)` and `ts_rank_cd` (`LIMIT HYBRID_SEARCH_LEXICAL_CANDIDATES`, default `100`), preventing syntax exceptions on arbitrary user queries.
- **Trade-offs & Limitations:**
  - *Pros:* Zero extra search infrastructure (no Elasticsearch/Redis), exact tenant/subject permission enforcement inside both legs, deterministic bounded latency, and model-version isolation.
  - *Cons:* Pagination (`total`, `has_more`) applies to the bounded fused candidate pool rather than an exhaustive full-table count; very high-scale selective tenant/subject filtering may later warrant partial/partitioned HNSW indexes or `memory_embeddings` tenant denormalization.

## ADR-015: Pluggable Embedding Providers (OpenAI + Google Gemini) Behind a Shared Protocol
- **Status:** Accepted
- **Context:** Deployment environments may lack OpenAI billing. Embeddings must remain a single 1,536-dim `vector(1536)` space per `(provider, model, model_version)` tuple without mixing incompatible vector spaces.
- **Decision:**
  - `EMBEDDING_PROVIDER` selects the provider (`openai` default, `gemini` supported); `EMBEDDING_MODEL`, `EMBEDDING_MODEL_VERSION`, `EMBEDDING_DIMENSIONS` (fixed at `1536`), and `EMBEDDING_API_KEY` are shared across providers. Unknown providers fail fast with `EmbeddingConfigurationError` — there is no silent fallback.
  - `GeminiEmbeddingProvider` uses the official `google-genai` SDK (`client.aio.models.embed_content`) with `gemini-embedding-001` and `output_dimensionality=1536`, mapping document writes to `RETRIEVAL_DOCUMENT` and search queries to `RETRIEVAL_QUERY` task types via an optional `task_type` keyword on `EmbeddingProvider.embed_text` (providers without task-type support ignore it).
  - Gemini errors map onto the existing contract: HTTP 429 → `EmbeddingRateLimitError`, other API/transport/server failures → `EmbeddingProviderError`, SDK timeouts → `EmbeddingTimeoutError`, and malformed/missing/wrong-dimension/non-finite vectors → `EmbeddingValidationError` via the shared `validate_embedding_vector`.
  - `memory_embeddings` uniqueness and retrieval filtering on `(provider, model, model_version, dimensions)` already guarantee vectors from different models are never compared; switching providers requires re-embedding stored memories.
- **Trade-offs:** The GenAI SDK exposes a single per-request timeout (mapped from `EMBEDDING_READ_TIMEOUT_SECONDS`); document/query task typing is a Gemini-only capability that other providers may adopt later.
