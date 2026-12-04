import os

# Provide deterministic test defaults before test modules import app.main
os.environ.setdefault("ENVIRONMENT", "test")
os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+psycopg://postgres:postgres@localhost:5432/contextvault_test",
)
