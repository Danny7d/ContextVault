from pathlib import Path

from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy import create_engine, inspect, text

import app.models  # noqa: F401
from alembic import command
from app.core.config import get_settings
from app.core.database import Base
from tests.conftest import (
    ensure_isolated_test_database_exists,
    get_isolated_test_database_url,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _make_alembic_config(database_url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    cfg.attributes["configure_logger"] = False
    return cfg


def test_alembic_upgrade_downgrade_and_schema_parity() -> None:
    test_db_url = get_isolated_test_database_url(get_settings().DATABASE_URL)
    ensure_isolated_test_database_exists(test_db_url)
    alembic_cfg = _make_alembic_config(test_db_url)

    # Start clean on the isolated test DB, verify full upgrade -> downgrade -> upgrade cycle
    command.downgrade(alembic_cfg, "base")
    command.upgrade(alembic_cfg, "head")

    engine = create_engine(test_db_url)
    try:
        with engine.connect() as conn:
            inspector = inspect(conn)
            tables = set(inspector.get_table_names())
            assert set(Base.metadata.tables.keys()).issubset(tables)

            ext_present = conn.execute(
                text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
            ).scalar()
            assert ext_present == 1

            migration_ctx = MigrationContext.configure(
                conn,
                opts={"compare_type": True, "compare_server_default": True},
            )
            diffs = compare_metadata(migration_ctx, Base.metadata)
            assert diffs == []

            # Verify specialized GIN and HNSW indexes exist
            memories_indexes = {idx["name"] for idx in inspector.get_indexes("memories")}
            assert {
                "ix_memories_content_tsv",
                "ix_memories_metadata",
                "ix_memories_tags",
                "ix_memories_namespace_subject_created",
            }.issubset(memories_indexes)

            embedding_indexes = {idx["name"] for idx in inspector.get_indexes("memory_embeddings")}
            assert "ix_memory_embeddings_embedding_hnsw" in embedding_indexes

            # Verify composite foreign keys on tenant-scoped tables
            perm_fks = {
                tuple(fk["constrained_columns"])
                for fk in inspector.get_foreign_keys("agent_namespace_permissions")
            }
            assert ("agent_id", "application_id") in perm_fks
            assert ("namespace_id", "application_id") in perm_fks

            api_key_fks = {
                tuple(fk["constrained_columns"]) for fk in inspector.get_foreign_keys("api_keys")
            }
            assert ("agent_id", "application_id") in api_key_fks

            memory_fks = {
                tuple(fk["constrained_columns"]) for fk in inspector.get_foreign_keys("memories")
            }
            assert ("namespace_id", "application_id") in memory_fks
    finally:
        engine.dispose()

    # Verify downgrade removes all application tables and pgvector extension cleanly
    command.downgrade(alembic_cfg, "base")
    engine = create_engine(test_db_url)
    try:
        with engine.connect() as conn:
            inspector = inspect(conn)
            remaining = set(inspector.get_table_names()) - {"alembic_version"}
            assert remaining == set()
            ext_present = conn.execute(
                text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
            ).scalar()
            assert ext_present is None
    finally:
        engine.dispose()

    # Leave the isolated test DB upgraded at head for integrity tests
    command.upgrade(alembic_cfg, "head")
