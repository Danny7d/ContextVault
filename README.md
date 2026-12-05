# ContextVault

Long-term memory infrastructure platform for AI agents and applications.

## Project Structure

```text
contextvault/
├── frontend/           # Next.js (TypeScript, App Router, Tailwind CSS, ESLint)
├── backend/            # FastAPI (Python, SQLAlchemy 2.0, Alembic, Pydantic)
├── docs/               # Architecture decisions (decisions.md) & API docs (api.md)
├── docker-compose.yml  # Development-only PostgreSQL + pgvector database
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
