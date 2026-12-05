import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from alembic import command
from app.core.config import get_settings
from app.core.database import create_db_engine
from app.models import (
    Agent,
    AgentNamespacePermission,
    ApiKey,
    ApiUsageLog,
    Application,
    IdempotencyKey,
    Memory,
    MemoryEmbedding,
    Namespace,
    User,
    UserSession,
)
from tests.conftest import (
    ensure_isolated_test_database_exists,
    get_isolated_test_database_url,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def migrated_test_db_url() -> str:
    test_db_url = get_isolated_test_database_url(get_settings().DATABASE_URL)
    ensure_isolated_test_database_exists(test_db_url)

    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", test_db_url.replace("%", "%%"))
    cfg.attributes["configure_logger"] = False
    command.upgrade(cfg, "head")
    return test_db_url


@pytest.fixture
async def db_session(migrated_test_db_url: str) -> AsyncIterator[AsyncSession]:
    """Provide an isolated AsyncSession wrapped in an outer rolled-back transaction."""
    engine = create_db_engine(migrated_test_db_url)
    try:
        async with engine.connect() as conn:
            outer_tx = await conn.begin()
            session = AsyncSession(bind=conn, expire_on_commit=False, autoflush=False)
            try:
                yield session
            finally:
                await session.close()
                await outer_tx.rollback()
    finally:
        await engine.dispose()


def _unit_vector(fill: float = 0.01) -> list[float]:
    return [fill] * 1536


async def _create_app_bundle(
    session: AsyncSession, suffix: str
) -> tuple[User, Application, Namespace, Agent]:
    user = User(email=f"owner-{suffix}@contextvault.dev", password_hash="argon2id$hash")
    session.add(user)
    await session.flush()

    app_record = Application(user_id=user.id, name=f"App {suffix}", slug=f"app-{suffix}")
    session.add(app_record)
    await session.flush()

    ns = Namespace(application_id=app_record.id, name="Support", slug="support")
    agent = Agent(application_id=app_record.id, name="SupportBot")
    session.add_all([ns, agent])
    await session.flush()
    return user, app_record, ns, agent


async def test_uniqueness_constraints_enforced(db_session: AsyncSession) -> None:
    user_a, app_a, ns_a, agent_a = await _create_app_bundle(db_session, "uniq")
    user_b, app_b, _, agent_b = await _create_app_bundle(db_session, "uniq-other")

    # Duplicate user email rejected
    async with db_session.begin_nested():
        db_session.add(User(email="owner-uniq@contextvault.dev", password_hash="x"))
        with pytest.raises(IntegrityError):
            await db_session.flush()

    # Duplicate application slug for same user rejected; same slug for different user allowed
    async with db_session.begin_nested():
        db_session.add(Application(user_id=user_a.id, name="Dup App", slug="app-uniq"))
        with pytest.raises(IntegrityError):
            await db_session.flush()
    db_session.add(Application(user_id=user_b.id, name="Same Slug Other User", slug="app-uniq"))
    await db_session.flush()

    # Duplicate namespace slug within same application rejected; allowed in another app
    async with db_session.begin_nested():
        db_session.add(Namespace(application_id=app_a.id, name="Other", slug="support"))
        with pytest.raises(IntegrityError):
            await db_session.flush()
    assert app_b.id != app_a.id  # _create_app_bundle already created slug="support" in app_b

    # Duplicate agent name within same application rejected
    async with db_session.begin_nested():
        db_session.add(Agent(application_id=app_a.id, name="SupportBot"))
        with pytest.raises(IntegrityError):
            await db_session.flush()

    # Duplicate agent-namespace permission rejected
    db_session.add(
        AgentNamespacePermission(
            application_id=app_a.id,
            agent_id=agent_a.id,
            namespace_id=ns_a.id,
            can_read=True,
        )
    )
    await db_session.flush()
    async with db_session.begin_nested():
        db_session.add(
            AgentNamespacePermission(
                application_id=app_a.id,
                agent_id=agent_a.id,
                namespace_id=ns_a.id,
                can_write=True,
            )
        )
        with pytest.raises(IntegrityError):
            await db_session.flush()

    # Duplicate API key hash rejected
    db_session.add(
        ApiKey(
            application_id=app_a.id,
            agent_id=agent_a.id,
            name="primary",
            key_prefix="cv_live_abc",
            key_hash="a" * 64,
        )
    )
    await db_session.flush()
    async with db_session.begin_nested():
        db_session.add(
            ApiKey(
                application_id=app_a.id,
                agent_id=agent_a.id,
                name="duplicate-hash",
                key_prefix="cv_live_def",
                key_hash="a" * 64,
            )
        )
        with pytest.raises(IntegrityError):
            await db_session.flush()

    # Duplicate idempotency key per agent rejected; same key for different agent allowed
    expires = datetime.now(UTC) + timedelta(hours=24)
    db_session.add(
        IdempotencyKey(
            agent_id=agent_a.id,
            idempotency_key="idem-1",
            request_hash="b" * 64,
            status="in_progress",
            expires_at=expires,
        )
    )
    await db_session.flush()
    async with db_session.begin_nested():
        db_session.add(
            IdempotencyKey(
                agent_id=agent_a.id,
                idempotency_key="idem-1",
                request_hash="b" * 64,
                status="in_progress",
                expires_at=expires,
            )
        )
        with pytest.raises(IntegrityError):
            await db_session.flush()
    db_session.add(
        IdempotencyKey(
            agent_id=agent_b.id,
            idempotency_key="idem-1",
            request_hash="b" * 64,
            status="completed",
            status_code=201,
            expires_at=expires,
        )
    )
    await db_session.flush()


async def test_embedding_model_version_uniqueness_and_dimension_check(
    db_session: AsyncSession,
) -> None:
    _, app_a, ns_a, agent_a = await _create_app_bundle(db_session, "emb")

    memory = Memory(
        application_id=app_a.id,
        namespace_id=ns_a.id,
        created_by_agent_id=agent_a.id,
        subject_id="cust_42",
        content="Customer prefers email invoices over PDF attachments.",
        metadata_={"channel": "email"},
        tags=["billing", "preference"],
    )
    db_session.add(memory)
    await db_session.flush()

    # Version 1 succeeds
    db_session.add(
        MemoryEmbedding(
            memory_id=memory.id,
            provider="openai",
            model="text-embedding-3-small",
            model_version="1",
            dimensions=1536,
            embedding=_unit_vector(0.02),
        )
    )
    await db_session.flush()

    # Different model version for same memory succeeds
    db_session.add(
        MemoryEmbedding(
            memory_id=memory.id,
            provider="openai",
            model="text-embedding-3-small",
            model_version="2",
            dimensions=1536,
            embedding=_unit_vector(0.03),
        )
    )
    await db_session.flush()

    # Duplicate (memory_id, provider, model, model_version) fails
    async with db_session.begin_nested():
        db_session.add(
            MemoryEmbedding(
                memory_id=memory.id,
                provider="openai",
                model="text-embedding-3-small",
                model_version="1",
                dimensions=1536,
                embedding=_unit_vector(0.04),
            )
        )
        with pytest.raises(IntegrityError):
            await db_session.flush()

    # Non-MVP dimension fails CHECK constraint
    async with db_session.begin_nested():
        db_session.add(
            MemoryEmbedding(
                memory_id=memory.id,
                provider="other",
                model="small-768",
                model_version="1",
                dimensions=768,
                embedding=_unit_vector(0.05),
            )
        )
        with pytest.raises(IntegrityError):
            await db_session.flush()


async def test_cross_application_relationships_rejected_by_composite_fks(
    db_session: AsyncSession,
) -> None:
    _, app_a, ns_a, agent_a = await _create_app_bundle(db_session, "cross-a")
    _, app_b, ns_b, agent_b = await _create_app_bundle(db_session, "cross-b")

    # Cannot link agent_a to ns_b using app_a.id
    async with db_session.begin_nested():
        db_session.add(
            AgentNamespacePermission(
                application_id=app_a.id,
                agent_id=agent_a.id,
                namespace_id=ns_b.id,
                can_read=True,
            )
        )
        with pytest.raises(IntegrityError):
            await db_session.flush()

    # Cannot link agent_a to ns_b using app_b.id
    async with db_session.begin_nested():
        db_session.add(
            AgentNamespacePermission(
                application_id=app_b.id,
                agent_id=agent_a.id,
                namespace_id=ns_b.id,
                can_read=True,
            )
        )
        with pytest.raises(IntegrityError):
            await db_session.flush()

    # Cannot bind API key in app_b to agent_a
    async with db_session.begin_nested():
        db_session.add(
            ApiKey(
                application_id=app_b.id,
                agent_id=agent_a.id,
                name="cross-app-key",
                key_prefix="cv_live_bad",
                key_hash="c" * 64,
            )
        )
        with pytest.raises(IntegrityError):
            await db_session.flush()

    # Cannot insert memory claiming app_b into ns_a
    async with db_session.begin_nested():
        db_session.add(
            Memory(
                application_id=app_b.id,
                namespace_id=ns_a.id,
                created_by_agent_id=agent_b.id,
                content="Cross-tenant memory should be rejected.",
            )
        )
        with pytest.raises(IntegrityError):
            await db_session.flush()


async def test_check_constraints_enforced(db_session: AsyncSession) -> None:
    _, app_a, ns_a, agent_a = await _create_app_bundle(db_session, "chk")

    # Boundary importance scores (0.0 and 1.0) succeed
    db_session.add_all(
        [
            Memory(
                application_id=app_a.id,
                namespace_id=ns_a.id,
                content="Min score",
                importance_score=0.0,
            ),
            Memory(
                application_id=app_a.id,
                namespace_id=ns_a.id,
                content="Max score",
                importance_score=1.0,
            ),
        ]
    )
    await db_session.flush()

    for bad_score in (-0.1, 1.5):
        async with db_session.begin_nested():
            db_session.add(
                Memory(
                    application_id=app_a.id,
                    namespace_id=ns_a.id,
                    content="Invalid importance score",
                    importance_score=bad_score,
                )
            )
            with pytest.raises(IntegrityError):
                await db_session.flush()

    async with db_session.begin_nested():
        db_session.add(
            IdempotencyKey(
                agent_id=agent_a.id,
                idempotency_key="bad-status",
                request_hash="d" * 64,
                status="pending",
                expires_at=datetime.now(UTC) + timedelta(hours=1),
            )
        )
        with pytest.raises(IntegrityError):
            await db_session.flush()

    async with db_session.begin_nested():
        db_session.add(
            ApiUsageLog(
                application_id=app_a.id,
                agent_id=agent_a.id,
                method="POST",
                path="/v1/memories",
                status_code=201,
                latency_ms=-1,
            )
        )
        with pytest.raises(IntegrityError):
            await db_session.flush()


async def test_cascades_set_null_and_generated_tsvector(db_session: AsyncSession) -> None:
    user, app_a, ns_a, agent_a = await _create_app_bundle(db_session, "cascade")

    memory = Memory(
        application_id=app_a.id,
        namespace_id=ns_a.id,
        created_by_agent_id=agent_a.id,
        subject_id="cust_99",
        content="Customer requested expedited shipping on order 8842.",
    )
    db_session.add(memory)
    await db_session.flush()

    embedding = MemoryEmbedding(
        memory_id=memory.id,
        provider="openai",
        model="text-embedding-3-small",
        model_version="1",
        dimensions=1536,
        embedding=_unit_vector(0.1),
    )
    api_key = ApiKey(
        application_id=app_a.id,
        agent_id=agent_a.id,
        name="bot-key",
        key_prefix="cv_live_123",
        key_hash="e" * 64,
    )
    permission = AgentNamespacePermission(
        application_id=app_a.id,
        agent_id=agent_a.id,
        namespace_id=ns_a.id,
        can_read=True,
        can_write=True,
    )
    idem = IdempotencyKey(
        agent_id=agent_a.id,
        idempotency_key="cascade-idem",
        request_hash="f" * 64,
        status="completed",
        status_code=201,
        expires_at=datetime.now(UTC) + timedelta(hours=24),
    )
    db_session.add_all([embedding, api_key, permission, idem])
    await db_session.flush()

    usage_log = ApiUsageLog(
        application_id=app_a.id,
        agent_id=agent_a.id,
        api_key_id=api_key.id,
        method="POST",
        path="/v1/memories",
        status_code=201,
        latency_ms=12,
    )
    db_session.add(usage_log)
    await db_session.flush()

    user_id = user.id
    app_id = app_a.id
    ns_id = ns_a.id
    agent_id = agent_a.id
    memory_id = memory.id
    embedding_id = embedding.id
    api_key_id = api_key.id
    permission_id = permission.id
    idem_id = idem.id
    usage_log_id = usage_log.id

    # Verify PostgreSQL generated content_tsv matches full-text query
    matched_id = await db_session.scalar(
        select(Memory.id).where(
            Memory.id == memory_id,
            text("content_tsv @@ plainto_tsquery('english', 'expedited shipping')"),
        )
    )
    assert matched_id == memory_id

    # Verify pgvector cosine_distance query executes cleanly
    nearest_memory_id = await db_session.scalar(
        select(MemoryEmbedding.memory_id)
        .order_by(MemoryEmbedding.embedding.cosine_distance(_unit_vector(0.1)))
        .limit(1)
    )
    assert nearest_memory_id == memory_id

    # Deleting ApiKey sets ApiUsageLog.api_key_id to NULL without deleting log
    await db_session.execute(text("DELETE FROM api_keys WHERE id = :id"), {"id": api_key_id})
    db_session.expire_all()
    refreshed_log = await db_session.get(ApiUsageLog, usage_log_id)
    assert refreshed_log is not None
    assert refreshed_log.api_key_id is None
    assert refreshed_log.agent_id == agent_id

    # Deleting Agent cascades remaining ApiKey/permissions/idempotency keys and sets FKs to NULL
    await db_session.execute(text("DELETE FROM agents WHERE id = :id"), {"id": agent_id})
    db_session.expire_all()

    refreshed_memory = await db_session.get(Memory, memory_id)
    assert refreshed_memory is not None
    assert refreshed_memory.created_by_agent_id is None
    refreshed_log_after_agent = await db_session.get(ApiUsageLog, usage_log_id)
    assert refreshed_log_after_agent is not None
    assert refreshed_log_after_agent.agent_id is None
    assert await db_session.get(AgentNamespacePermission, permission_id) is None
    assert await db_session.get(IdempotencyKey, idem_id) is None

    # Deleting Memory cascades and physically deletes MemoryEmbedding
    await db_session.execute(text("DELETE FROM memories WHERE id = :id"), {"id": memory_id})
    db_session.expire_all()
    assert await db_session.get(MemoryEmbedding, embedding_id) is None

    # Re-add memory & session, then delete User to verify top-level cascade across all children
    mem2 = Memory(
        application_id=app_id,
        namespace_id=ns_id,
        content="Follow-up memory",
    )
    user_session = UserSession(
        user_id=user_id,
        token_hash="1" * 64,
        csrf_token_hash="2" * 64,
        expires_at=datetime.now(UTC) + timedelta(hours=24),
    )
    db_session.add_all([mem2, user_session])
    await db_session.flush()
    mem2_id: uuid.UUID = mem2.id
    user_session_id: uuid.UUID = user_session.id

    await db_session.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})
    db_session.expire_all()
    assert await db_session.get(Application, app_id) is None
    assert await db_session.get(Namespace, ns_id) is None
    assert await db_session.get(Memory, mem2_id) is None
    assert await db_session.get(ApiUsageLog, usage_log_id) is None
    assert await db_session.get(UserSession, user_session_id) is None


def test_dev_database_was_not_dropped(migrated_test_db_url: str) -> None:
    """Sanity guard confirming tests target `*_test` rather than the dev database."""
    assert migrated_test_db_url.endswith("_test")
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    expected_head = ScriptDirectory.from_config(cfg).get_current_head()

    dev_engine = create_engine(get_settings().DATABASE_URL)
    try:
        with dev_engine.connect() as conn:
            rev = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
            assert rev == expected_head
    finally:
        dev_engine.dispose()
