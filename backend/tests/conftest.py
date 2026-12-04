import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

# Only inject a fallback DSN when neither environment variables nor a root .env exist.
if not os.environ.get("DATABASE_URL") and not (REPO_ROOT / ".env").exists():
    os.environ.setdefault("ENVIRONMENT", "test")
    os.environ.setdefault(
        "DATABASE_URL",
        "postgresql+psycopg://postgres:postgres@localhost:5432/contextvault_test",
    )
