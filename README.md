# ContextVault

Long-term memory infrastructure platform for AI agents and applications.

## Project Structure

```text
contextvault/
├── frontend/           # Next.js (TypeScript, App Router, Tailwind CSS, ESLint)
├── backend/            # FastAPI (Python, SQLAlchemy 2.0, Alembic, Pydantic)
├── docs/               # Architecture decisions & documentation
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

```bash
cd frontend
npm run dev
```

### Backend

```bash
cd backend
source .venv/bin/activate
uvicorn app.main:app --reload
```
