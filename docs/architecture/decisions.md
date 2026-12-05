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
  - **Concurrent in-flight requests:** Atomically claim the key as `in_progress` (`INSERT ... ON CONFLICT DO NOTHING`); a concurrent request hitting an active `in_progress` key returns `409 Conflict` (`Retry-After` or clear in-progress error) so duplicate embeddings are never generated. Failed/crashed attempts remove or release the `in_progress` lock so safe retries succeed.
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
