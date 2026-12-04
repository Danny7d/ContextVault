# ContextVault

Local full-stack development workspace for **ContextVault**.

## Project Structure

```text
contextvault/
├── frontend/   # Next.js (TypeScript, App Router, Tailwind CSS, ESLint)
├── backend/    # FastAPI (Python, SQLAlchemy 2.0, Alembic, Pydantic)
├── docs/       # Project documentation
├── .gitignore
├── .env.example
└── README.md
```

## Prerequisites

- Node.js & npm
- Python 3.12+
- Git

## Environment Setup

Copy `.env.example` to `.env` when you are ready to configure local services:

```bash
cp .env.example .env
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
