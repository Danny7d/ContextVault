import os
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

REPO_ROOT = Path(__file__).resolve().parents[2]

# Tests always run as ENVIRONMENT=test unless a test overrides it explicitly.
os.environ.setdefault("ENVIRONMENT", "test")

# Deterministic fake embedders produce identical vectors, which would trigger
# write-time dedupe in unrelated tests. Dedupe has dedicated coverage instead.
os.environ.setdefault("MEMORY_DEDUPE_SIMILARITY", "0")

# Only inject a fallback DSN when neither environment variables nor a root .env exist.
if not os.environ.get("DATABASE_URL") and not (REPO_ROOT / ".env").exists():
    os.environ.setdefault(
        "DATABASE_URL",
        "postgresql+psycopg://postgres:postgres@localhost:5432/contextvault_test",
    )


def get_isolated_test_database_url(base_url: str) -> str:
    """Derive a dedicated `*_test` database URL so dev DB data is never touched."""
    url = make_url(base_url)
    db_name = url.database or "contextvault"
    if not db_name.endswith("_test"):
        url = url.set(database=f"{db_name}_test")
    return url.render_as_string(hide_password=False)


def ensure_isolated_test_database_exists(test_url_str: str) -> None:
    """Create the dedicated test database if missing without altering any other database."""
    test_url = make_url(test_url_str)
    target_db = test_url.database
    assert target_db and target_db.endswith("_test"), (
        f"Refusing to run destructive migration tests against non-test DB: {target_db}"
    )

    admin_url = test_url.set(database="postgres")
    engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            exists = conn.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :db_name"),
                {"db_name": target_db},
            ).scalar()
            if not exists:
                conn.execute(text(f'CREATE DATABASE "{target_db}"'))
    finally:
        engine.dispose()
