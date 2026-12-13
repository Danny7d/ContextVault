# ContextVault

**Long-term memory infrastructure for AI agents and applications.**

ContextVault gives your agents durable, searchable memory that survives across sessions, conversations, and devices. Agents store facts, preferences, and events; retrieve the right context when they need it; and stay isolated per application, namespace, and subject.

It is a multi-tenant platform with a human control plane (dashboard) and a machine data plane (API keys for agents).

## What it does

- **Persistent memory for agents** — Store structured memories (content + metadata + tags + importance + optional expiry) with automatic vector embeddings.
- **Hybrid retrieval** — Semantic search (pgvector HNSW cosine) combined with full-text search, ranked by Reciprocal Rank Fusion, so agents find both paraphrases and exact keywords.
- **Multi-tenant isolation** — Applications → Namespaces → Agents. Agents start with zero access; you grant explicit `can_read` / `can_write` / `can_delete` per namespace.
- **Subject isolation** — Optional `subject_id` (e.g. customer ID) so one namespace can hold per-entity memories without creating a namespace per customer.
- **Secure machine auth** — API keys in the form `cv_live_<prefix>_<secret>`, stored only as peppered HMAC digests, revocable, with per-agent rate limiting.
- **Idempotent writes** — Safe retries via `Idempotency-Key` without duplicate memories or double embedding costs.
- **Control plane** — Register, log in, manage apps, namespaces, agents, permissions, and keys from a Next.js dashboard (HttpOnly sessions + CSRF, no tokens in localStorage).
- **Pluggable embeddings** — OpenAI or Google Gemini (1536-dim for MVP), with model/version isolation so vector spaces never mix.
- **Project continuity** — Projects with structured state, append-only event history, and stable `slug`/`external_ref` identifiers so any agent resolves the same project (e.g. by git remote URL) via get-or-create.
- **Agent session lifecycle** — The `cv` CLI and MCP tools give agents session-start briefings, durable memory capture, and session-end summaries; see [docs/agent-integrations.md](docs/agent-integrations.md).
- **Shared agent memory** — Developer-mode API keys share a namespace-scoped memory pool across agents (`subject_id NULL` + authorship tracking), while customer-scoped subject tokens stay strictly isolated.

Live demo: [contextvault-rho.vercel.app](https://contextvault-rho.vercel.app)

## Architecture at a glance

| Layer | Role |
|-------|------|
| **Frontend** | Next.js control plane — login, apps, agents, keys, permissions |
| **Backend** | FastAPI — human session auth + machine Bearer API |
| **Database** | PostgreSQL 16 + pgvector — relational metadata + HNSW vectors + full-text |

Memories are written and searched by agents using API keys. Humans never touch the data plane; agents never touch the control plane.

See [docs/api.md](docs/api.md) for the full API contract, [docs/agent-integrations.md](docs/agent-integrations.md) for connecting AI agents (MCP + `cv` CLI hooks), and [docs/architecture/decisions.md](docs/architecture/decisions.md) for the design rationale.

## Project Structure

```text
contextvault/
├── frontend/           # Next.js (TypeScript, App Router, Tailwind CSS, ESLint)
├── backend/            # FastAPI (Python, SQLAlchemy 2.0, Alembic, Pydantic)
├── cli/cv              # Stdlib-only agent CLI: briefing, remember, session hooks
├── integrations/       # Ready-to-paste agent configs (Claude Code, AGENTS.md)
├── docs/               # Architecture decisions, API docs & agent integrations
├── docker-compose.yml  # Development-only PostgreSQL + pgvector
├── .gitignore
├── .env.example
└── README.md
```

## Prerequisites

- Node.js & npm
- Python 3.12+
- Docker & Docker Compose (`docker-compose-v2`)
- Git

## Environment Setup

Copy `.env.example` to `.env` and fill in your local values (`.env` is gitignored and must never be committed):

```bash
cp .env.example .env
```

## Local Development Database (Development-Only)

`docker-compose.yml` runs `pgvector/pgvector:pg16` bound strictly to `127.0.0.1:5432` with persistent data in the named volume `contextvault_pgdata`.

Because `POSTGRES_USER` is created as a PostgreSQL superuser, Alembic migrations can enable `CREATE EXTENSION IF NOT EXISTS vector;` automatically without manual database configuration.

### Start the database

```bash
docker compose up -d
```

### Check status and health

```bash
docker compose ps
docker compose logs -f db
```

### Inspect with `psql`

```bash
# Using local psql client (reading credentials from .env)
psql "postgresql://$POSTGRES_USER:$POSTGRES_PASSWORD@127.0.0.1:5432/$POSTGRES_DB"

# Or inside the container
docker compose exec db psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"
```

### Stop the database (preserving data volume)

```bash
docker compose stop
```

To remove the container while keeping the persistent volume `contextvault_pgdata`:

```bash
docker compose down
```

## Running Locally

### Frontend

Set `NEXT_PUBLIC_API_BASE_URL` (defaults to `http://localhost:8000` for local development) and run the Next.js app:

```bash
cd frontend
npm run dev
```

Frontend control-plane pages (`/login`, `/register`, `/apps`, `/apps/[applicationId]`, `/apps/[applicationId]/agents/[agentId]`) use `credentials: "include"` with `HttpOnly` session cookies and an in-memory `X-CSRF-Token` header—never storing session tokens or raw API keys in `localStorage` or `sessionStorage`. See [API Documentation](docs/api.md) and [Architecture Decisions](docs/architecture/decisions.md) for endpoint contracts, machine API key security, rate limiting, and production cookie/CORS deployment arrangements.

### Backend

Configure `API_KEY_PEPPER` (required in staging/production), embedding provider settings (`EMBEDDING_PROVIDER` = `openai` or `gemini`, plus `EMBEDDING_MODEL`, `EMBEDDING_MODEL_VERSION`, `EMBEDDING_DIMENSIONS` = `1536`, `EMBEDDING_API_KEY`; `EMBEDDING_BASE_URL` applies to OpenAI only), memory lifecycle/idempotency limits (`MEMORY_MAX_CONTENT_LENGTH`, `IDEMPOTENCY_TTL_HOURS`), hybrid retrieval tuning (`HYBRID_SEARCH_VECTOR_CANDIDATES`, `HYBRID_SEARCH_LEXICAL_CANDIDATES`, `HYBRID_SEARCH_RRF_K`, `HYBRID_SEARCH_HNSW_EF_SEARCH`, `HYBRID_SEARCH_HNSW_ITERATIVE_SCAN`), and optional rate-limiting settings (`AGENT_RATE_LIMIT_ENABLED`, `AGENT_RATE_LIMIT_REQUESTS_PER_MINUTE`, `API_KEY_LAST_USED_TOUCH_SECONDS`) in `.env` (see `.env.example`).

Machine data-plane endpoints (`/v1/agents/me`, `/v1/memories`, `/v1/memories/{memory_id}`, `/v1/memories/search`) require `Authorization: Bearer cv_live_<prefix>_<secret>` API keys with explicit per-namespace permissions (`can_read`, `can_write`, `can_delete`). Hybrid retrieval (`POST /v1/memories/search`) combines `pgvector` HNSW cosine similarity and PostgreSQL `content_tsv` full-text search using Reciprocal Rank Fusion (`k=60`).

```bash
cd backend
source .venv/bin/activate
uvicorn app.main:app --reload
```

### Database Migrations (Alembic)

Alembic resolves `DATABASE_URL` dynamically from `.env` via `app.core.config.get_settings()`. Migrations enable `pgvector` (`CREATE EXTENSION IF NOT EXISTS vector`) and manage the core multi-tenant schema (`users`, `user_sessions`, `applications`, `namespaces`, `agents`, `agent_namespace_permissions`, `api_keys`, `agent_rate_limit_windows`, `memories`, `memory_embeddings`, `idempotency_keys`, `api_usage_logs`).

```bash
cd backend
source .venv/bin/activate
alembic current
alembic upgrade head
alembic check
```

### Backend Checks & Tests

Integration tests run against real PostgreSQL 16 + `pgvector`. Migration and integrity tests automatically target an isolated `*_test` database (for example `contextvault_test`) so existing development database data is preserved.

```bash
cd backend
source .venv/bin/activate
ruff check .
ruff format --check .
pytest -v
```
