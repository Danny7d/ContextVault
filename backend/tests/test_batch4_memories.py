import asyncio
import logging
import math
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from alembic.config import Config
from sqlalchemy import create_engine, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from alembic import command
from app.core.config import Settings, get_settings
from app.core.database import create_db_engine, create_session_factory
from app.core.security import hmac_hash_api_key
from app.main import create_app
from app.models import ApiKey, ApiUsageLog, IdempotencyKey, Memory, MemoryEmbedding
from app.services.embedding_service import (
    EmbeddingConfigurationError,
    EmbeddingProviderError,
    EmbeddingRateLimitError,
    EmbeddingTimeoutError,
    EmbeddingValidationError,
    OpenAIEmbeddingProvider,
)
from tests.conftest import (
    ensure_isolated_test_database_exists,
    get_isolated_test_database_url,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]


class FakeEmbeddingProvider:
    """Deterministic fake embedding provider for PostgreSQL integration tests."""

    def __init__(self, *, dimensions: int = 1536) -> None:
        self.provider_name = "openai"
        self.model_name = "text-embedding-3-small"
        self.model_version = "1"
        self.dimensions = dimensions
        self.calls: list[str] = []
        self.delay_seconds: float = 0.0
        self.fail_with: Exception | None = None

    async def embed_text(self, text_value: str, *, task_type: str = "document") -> list[float]:
        self.calls.append(text_value)
        if self.delay_seconds > 0:
            await asyncio.sleep(self.delay_seconds)
        if self.fail_with is not None:
            raise self.fail_with
        seed = (sum(ord(ch) for ch in text_value) % 97) + 1
        base = float(seed) / 100.0
        return [base if idx == 0 else 0.001 for idx in range(self.dimensions)]


@pytest.fixture(scope="module")
def test_db_url() -> str:
    url = get_isolated_test_database_url(get_settings().DATABASE_URL)
    ensure_isolated_test_database_exists(url)

    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    cfg.attributes["configure_logger"] = False
    command.upgrade(cfg, "head")
    return url


@pytest.fixture
async def batch4_env(
    test_db_url: str,
) -> AsyncIterator[tuple[httpx.AsyncClient, AsyncSession, Settings, FakeEmbeddingProvider]]:
    """Isolated FastAPI app, PostgreSQL session, and injected fake embedding provider."""
    assert test_db_url.endswith("_test")

    sync_engine = create_engine(test_db_url, isolation_level="AUTOCOMMIT")
    try:
        with sync_engine.connect() as conn:
            conn.execute(text("TRUNCATE TABLE users CASCADE"))
    finally:
        sync_engine.dispose()

    settings = Settings(
        _env_file=None,
        DATABASE_URL=test_db_url,
        ENVIRONMENT="test",
        CORS_ORIGINS=["http://localhost:3000"],
        API_KEY_PEPPER="batch4-test-pepper-at-least-32-chars",
        AGENT_RATE_LIMIT_ENABLED=True,
        AGENT_RATE_LIMIT_REQUESTS_PER_MINUTE=100,
    )
    application = create_app(settings)
    fake_embedder = FakeEmbeddingProvider()
    application.state.embedding_provider = fake_embedder

    db_engine = create_db_engine(test_db_url)
    session_factory = create_session_factory(db_engine)

    async with application.router.lifespan_context(application):
        transport = httpx.ASGITransport(app=application)
        async with (
            httpx.AsyncClient(transport=transport, base_url="http://testserver") as client,
            session_factory() as db_session,
        ):
            yield client, db_session, settings, fake_embedder

    await db_engine.dispose()


async def _setup_tenant(
    client: httpx.AsyncClient,
    settings: Settings,
    *,
    email: str,
    app_name: str = "Memory App",
) -> dict:
    reg = await client.post(
        "/v1/auth/register",
        json={"email": email, "password": "StrongPassword123!"},
    )
    assert reg.status_code == 201, reg.text
    csrf = reg.json()["csrf_token"]
    headers = {settings.CSRF_HEADER_NAME: csrf}

    app_data = (await client.post("/v1/apps", headers=headers, json={"name": app_name})).json()
    ns_primary = (
        await client.post(
            f"/v1/apps/{app_data['id']}/namespaces",
            headers=headers,
            json={"name": "Primary", "slug": "primary"},
        )
    ).json()
    ns_restricted = (
        await client.post(
            f"/v1/apps/{app_data['id']}/namespaces",
            headers=headers,
            json={"name": "Restricted", "slug": "restricted"},
        )
    ).json()

    writer_agent = (
        await client.post(
            f"/v1/apps/{app_data['id']}/agents",
            headers=headers,
            json={"name": "full-agent"},
        )
    ).json()
    await client.put(
        f"/v1/agents/{writer_agent['id']}/namespaces/{ns_primary['id']}/permissions",
        headers=headers,
        json={"can_read": True, "can_write": True, "can_delete": True},
    )
    writer_key = (
        await client.post(
            f"/v1/agents/{writer_agent['id']}/keys",
            headers=headers,
            json={"name": "full-key"},
        )
    ).json()

    readonly_agent = (
        await client.post(
            f"/v1/apps/{app_data['id']}/agents",
            headers=headers,
            json={"name": "reader-agent"},
        )
    ).json()
    await client.put(
        f"/v1/agents/{readonly_agent['id']}/namespaces/{ns_primary['id']}/permissions",
        headers=headers,
        json={"can_read": True, "can_write": False, "can_delete": False},
    )
    readonly_key = (
        await client.post(
            f"/v1/agents/{readonly_agent['id']}/keys",
            headers=headers,
            json={"name": "reader-key"},
        )
    ).json()

    return {
        "csrf": csrf,
        "app": app_data,
        "ns_primary": ns_primary,
        "ns_restricted": ns_restricted,
        "writer_agent": writer_agent,
        "writer_key": writer_key["api_key"],
        "readonly_agent": readonly_agent,
        "readonly_key": readonly_key["api_key"],
    }


async def test_openai_embedding_provider_validation_and_error_handling(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    secret_key = "sk-test-secret-do-not-leak-value"

    # Missing/placeholder API key raises configuration error
    unconfigured = OpenAIEmbeddingProvider(
        api_key="replace-with-key",
        model="text-embedding-3-small",
        model_version="1",
        dimensions=1536,
    )
    with pytest.raises(EmbeddingConfigurationError):
        await unconfigured.embed_text("hello")

    # Successful 1536-dim embedding
    ok_vector = [0.01] * 1536
    ok_provider = OpenAIEmbeddingProvider(
        api_key=secret_key,
        model="text-embedding-3-small",
        model_version="1",
        dimensions=1536,
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"data": [{"embedding": ok_vector}]})
        ),
    )
    result = await ok_provider.embed_text("hello")
    assert len(result) == 1536

    # Timeout handling
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    timeout_provider = OpenAIEmbeddingProvider(
        api_key=secret_key,
        model="text-embedding-3-small",
        model_version="1",
        dimensions=1536,
        transport=httpx.MockTransport(timeout_handler),
    )
    with pytest.raises(EmbeddingTimeoutError):
        await timeout_provider.embed_text("hello")

    # Upstream 429 rate limit
    rl_provider = OpenAIEmbeddingProvider(
        api_key=secret_key,
        model="text-embedding-3-small",
        model_version="1",
        dimensions=1536,
        transport=httpx.MockTransport(lambda req: httpx.Response(429, json={"error": "rate"})),
    )
    with pytest.raises(EmbeddingRateLimitError):
        await rl_provider.embed_text("hello")

    # Upstream 500 error
    err_provider = OpenAIEmbeddingProvider(
        api_key=secret_key,
        model="text-embedding-3-small",
        model_version="1",
        dimensions=1536,
        transport=httpx.MockTransport(lambda req: httpx.Response(500, text="server error")),
    )
    with pytest.raises(EmbeddingProviderError):
        await err_provider.embed_text("hello")

    # Dimension mismatch, NaN, and bool values rejected
    for bad_payload in (
        {"data": [{"embedding": [0.1] * 768}]},
        {"data": [{"embedding": [True] + [0.1] * 1535}]},
        {"data": []},
    ):
        bad_provider = OpenAIEmbeddingProvider(
            api_key=secret_key,
            model="text-embedding-3-small",
            model_version="1",
            dimensions=1536,
            transport=httpx.MockTransport(
                lambda req, body=bad_payload: httpx.Response(200, json=body)
            ),
        )
        with pytest.raises(EmbeddingValidationError):
            await bad_provider.embed_text("hello")

    # Malformed JSON & NaN rejected even if returned via custom JSON object
    bad_json_provider = OpenAIEmbeddingProvider(
        api_key=secret_key,
        model="text-embedding-3-small",
        model_version="1",
        dimensions=1536,
        transport=httpx.MockTransport(lambda req: httpx.Response(200, text="not-json")),
    )
    with pytest.raises(EmbeddingValidationError):
        await bad_json_provider.embed_text("hello")

    from app.services.embedding_service import get_embedding_provider, validate_embedding_vector

    with pytest.raises(EmbeddingValidationError):
        validate_embedding_vector([math.nan] + [0.0] * 1535, expected_dimensions=1536)

    bad_cfg = Settings(
        _env_file=None,
        DATABASE_URL="postgresql+psycopg://u:p@localhost:5432/cv",
        ENVIRONMENT="test",
        EMBEDDING_PROVIDER="unsupported-provider",
    )
    with pytest.raises(EmbeddingConfigurationError):
        get_embedding_provider(bad_cfg)

    assert secret_key not in caplog.text


async def test_batch3_shared_prefix_and_resilient_usage_logging(
    batch4_env: tuple[httpx.AsyncClient, AsyncSession, Settings, FakeEmbeddingProvider],
) -> None:
    client, db_session, settings, _ = batch4_env
    tenant = await _setup_tenant(client, settings, email="prefix-resilience@example.com")

    # Create two keys sharing the exact same non-secret prefix
    shared_prefix = "cv_live_deadbeef"
    raw_k1 = f"{shared_prefix}_{'A' * 43}"
    raw_k2 = f"{shared_prefix}_{'B' * 43}"
    pepper = settings.effective_api_key_pepper
    agent_id = uuid.UUID(tenant["writer_agent"]["id"])
    app_id = uuid.UUID(tenant["app"]["id"])

    db_session.add_all(
        [
            ApiKey(
                application_id=app_id,
                agent_id=agent_id,
                name="shared-1",
                key_prefix=shared_prefix,
                key_hash=hmac_hash_api_key(raw_k1, pepper=pepper),
            ),
            ApiKey(
                application_id=app_id,
                agent_id=agent_id,
                name="shared-2",
                key_prefix=shared_prefix,
                key_hash=hmac_hash_api_key(raw_k2, pepper=pepper),
            ),
        ]
    )
    await db_session.commit()

    # Both shared-prefix keys authenticate accurately, while a 3rd secret with same prefix fails
    assert (
        await client.get("/v1/agents/me", headers={"Authorization": f"Bearer {raw_k1}"})
    ).status_code == 200
    assert (
        await client.get("/v1/agents/me", headers={"Authorization": f"Bearer {raw_k2}"})
    ).status_code == 200
    assert (
        await client.get(
            "/v1/agents/me",
            headers={"Authorization": f"Bearer {shared_prefix}_{'C' * 43}"},
        )
    ).status_code == 401

    # Usage logging failure must NOT turn a successful request into an error
    from app.services.machine_auth_service import record_api_usage_log

    def broken_factory():
        raise RuntimeError("Simulated logging outage")

    await record_api_usage_log(
        broken_factory,  # type: ignore[arg-type]
        application_id=app_id,
        agent_id=agent_id,
        api_key_id=uuid.uuid4(),
        method="GET",
        path="/v1/agents/me",
        status_code=200,
        latency_ms=5,
    )


async def test_memory_creation_validation_rollback_and_isolation(
    batch4_env: tuple[httpx.AsyncClient, AsyncSession, Settings, FakeEmbeddingProvider],
) -> None:
    client, db_session, settings, fake_embedder = batch4_env
    tenant_a = await _setup_tenant(client, settings, email="mem-a@example.com")

    async with httpx.AsyncClient(
        transport=client._transport, base_url="http://testserver"
    ) as client_b:
        tenant_b = await _setup_tenant(client_b, settings, email="mem-b@example.com")

    # Human session cookie cannot access machine memory endpoints
    assert (
        await client.post(
            "/v1/memories",
            headers={settings.CSRF_HEADER_NAME: tenant_a["csrf"]},
            json={"namespace_id": tenant_a["ns_primary"]["id"], "content": "Nope"},
        )
    ).status_code == 401

    # Missing / nonexistent namespace -> 404
    assert (
        await client.post(
            "/v1/memories",
            headers={"Authorization": f"Bearer {tenant_a['writer_key']}"},
            json={"namespace_id": str(uuid.uuid4()), "content": "Hello"},
        )
    ).status_code == 404

    # Cross-application namespace -> 404
    assert (
        await client.post(
            "/v1/memories",
            headers={"Authorization": f"Bearer {tenant_a['writer_key']}"},
            json={"namespace_id": tenant_b["ns_primary"]["id"], "content": "Cross-tenant"},
        )
    ).status_code == 404

    # Missing write permission (read-only agent & unassigned restricted namespace) -> 403
    assert (
        await client.post(
            "/v1/memories",
            headers={"Authorization": f"Bearer {tenant_a['readonly_key']}"},
            json={"namespace_id": tenant_a["ns_primary"]["id"], "content": "Read-only"},
        )
    ).status_code == 403
    assert (
        await client.post(
            "/v1/memories",
            headers={"Authorization": f"Bearer {tenant_a['writer_key']}"},
            json={"namespace_id": tenant_a["ns_restricted"]["id"], "content": "No access"},
        )
    ).status_code == 403

    # Validation errors -> 422
    invalid_payloads = [
        {"namespace_id": tenant_a["ns_primary"]["id"], "content": "   "},
        {"namespace_id": tenant_a["ns_primary"]["id"], "content": "ok", "metadata": ["not", "obj"]},
        {"namespace_id": tenant_a["ns_primary"]["id"], "content": "ok", "tags": [""]},
        {
            "namespace_id": tenant_a["ns_primary"]["id"],
            "content": "ok",
            "tags": [f"t{i}" for i in range(33)],
        },
        {"namespace_id": tenant_a["ns_primary"]["id"], "content": "ok", "subject_id": "   "},
        {"namespace_id": tenant_a["ns_primary"]["id"], "content": "ok", "importance_score": 1.5},
        {
            "namespace_id": tenant_a["ns_primary"]["id"],
            "content": "ok",
            "expires_at": "2030-01-01T00:00:00",  # naive timestamp rejected
        },
        {
            "namespace_id": tenant_a["ns_primary"]["id"],
            "content": "ok",
            "expires_at": (datetime.now(UTC) - timedelta(minutes=1)).isoformat(),
        },
    ]
    for bad in invalid_payloads:
        resp = await client.post(
            "/v1/memories",
            headers={"Authorization": f"Bearer {tenant_a['writer_key']}"},
            json=bad,
        )
        assert resp.status_code == 422, (
            f"Expected 422 for {bad}, got {resp.status_code}: {resp.text}"
        )

    # Embedding provider failure rolls back transaction completely (zero orphaned Memory rows)
    fake_embedder.fail_with = EmbeddingTimeoutError("upstream timeout")
    fail_resp = await client.post(
        "/v1/memories",
        headers={"Authorization": f"Bearer {tenant_a['writer_key']}"},
        json={"namespace_id": tenant_a["ns_primary"]["id"], "content": "Should rollback"},
    )
    assert fail_resp.status_code == 504
    fake_embedder.fail_with = None
    assert (await db_session.scalars(select(Memory))).all() == []

    # Valid creation ignores client-supplied application_id and created_by_agent_id
    create_resp = await client.post(
        "/v1/memories",
        headers={"Authorization": f"Bearer {tenant_a['writer_key']}"},
        json={
            "application_id": tenant_b["app"]["id"],
            "created_by_agent_id": tenant_b["writer_agent"]["id"],
            "namespace_id": tenant_a["ns_primary"]["id"],
            "subject_id": "cust_12345",
            "content": "Customer prefers email communication.",
            "metadata": {"source": "support_conversation"},
            "tags": ["communication", "preference", "communication"],
            "importance_score": 0.8,
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    created = create_resp.json()
    assert created["application_id"] == tenant_a["app"]["id"]
    assert created["created_by_agent_id"] == tenant_a["writer_agent"]["id"]
    assert created["tags"] == ["communication", "preference"]
    assert created["version"] == 1
    assert "embedding" not in created

    # Verify Memory + MemoryEmbedding persisted cleanly in PostgreSQL
    emb_row = await db_session.scalar(
        select(MemoryEmbedding).where(MemoryEmbedding.memory_id == uuid.UUID(created["id"]))
    )
    assert emb_row is not None
    assert emb_row.provider == "openai"
    assert emb_row.model == "text-embedding-3-small"
    assert emb_row.dimensions == 1536
    assert len(emb_row.embedding) == 1536

    # Inactive agent cannot create memories
    await client.patch(
        f"/v1/agents/{tenant_a['writer_agent']['id']}",
        headers={settings.CSRF_HEADER_NAME: tenant_a["csrf"]},
        json={"is_active": False},
    )
    inactive_resp = await client.post(
        "/v1/memories",
        headers={"Authorization": f"Bearer {tenant_a['writer_key']}"},
        json={"namespace_id": tenant_a["ns_primary"]["id"], "content": "Inactive agent"},
    )
    assert inactive_resp.status_code == 401


async def test_memory_idempotency_concurrency_failures_and_expiry(
    batch4_env: tuple[httpx.AsyncClient, AsyncSession, Settings, FakeEmbeddingProvider],
) -> None:
    client, db_session, settings, fake_embedder = batch4_env
    tenant_a = await _setup_tenant(client, settings, email="idem-a@example.com")
    base_payload = {
        "namespace_id": tenant_a["ns_primary"]["id"],
        "subject_id": "cust_idem",
        "content": "Idempotent memory content.",
        "metadata": {"channel": "chat"},
        "tags": ["vip"],
        "importance_score": 0.9,
    }

    # 1) Same key + same payload replays original result without re-embedding
    r1 = await client.post(
        "/v1/memories",
        headers={
            "Authorization": f"Bearer {tenant_a['writer_key']}",
            "Idempotency-Key": "req-001",
        },
        json=base_payload,
    )
    assert r1.status_code == 201
    assert len(fake_embedder.calls) == 1

    r2 = await client.post(
        "/v1/memories",
        headers={
            "Authorization": f"Bearer {tenant_a['writer_key']}",
            "Idempotency-Key": "req-001",
        },
        json=base_payload,
    )
    assert r2.status_code == 201
    assert r2.headers.get("X-Idempotency-Replayed") == "true"
    assert r2.json() == r1.json()
    assert len(fake_embedder.calls) == 1

    # 2) Same key + different payload -> 409 Conflict
    diff_resp = await client.post(
        "/v1/memories",
        headers={
            "Authorization": f"Bearer {tenant_a['writer_key']}",
            "Idempotency-Key": "req-001",
        },
        json={**base_payload, "content": "Modified content"},
    )
    assert diff_resp.status_code == 409

    # 3) Failed attempt releases in_progress lock so safe retry succeeds
    fake_embedder.fail_with = EmbeddingProviderError("temporary outage")
    failed = await client.post(
        "/v1/memories",
        headers={
            "Authorization": f"Bearer {tenant_a['writer_key']}",
            "Idempotency-Key": "req-retry",
        },
        json=base_payload,
    )
    assert failed.status_code == 503
    fake_embedder.fail_with = None

    retried = await client.post(
        "/v1/memories",
        headers={
            "Authorization": f"Bearer {tenant_a['writer_key']}",
            "Idempotency-Key": "req-retry",
        },
        json=base_payload,
    )
    assert retried.status_code == 201
    assert retried.json()["id"] != r1.json()["id"]

    # 4) Concurrent duplicate requests with same key: 1 succeeds, other gets 409 in-progress
    calls_before = len(fake_embedder.calls)
    fake_embedder.delay_seconds = 0.2

    async def fire_concurrent() -> httpx.Response:
        return await client.post(
            "/v1/memories",
            headers={
                "Authorization": f"Bearer {tenant_a['writer_key']}",
                "Idempotency-Key": "req-concurrent",
            },
            json={**base_payload, "content": "Concurrent write"},
        )

    c1, c2 = await asyncio.gather(fire_concurrent(), fire_concurrent())
    fake_embedder.delay_seconds = 0.0
    assert sorted([c1.status_code, c2.status_code]) == [201, 409]
    assert len(fake_embedder.calls) == calls_before + 1
    conflict_resp = c1 if c1.status_code == 409 else c2
    assert conflict_resp.headers.get("Retry-After") == "1"

    # 5) Expired idempotency record is replaced atomically on reuse
    idem_row = await db_session.scalar(
        select(IdempotencyKey).where(IdempotencyKey.idempotency_key == "req-001")
    )
    assert idem_row is not None
    assert tenant_a["writer_key"] not in (idem_row.request_hash or "")
    idem_row.expires_at = datetime.now(UTC) - timedelta(seconds=10)
    await db_session.commit()

    reused = await client.post(
        "/v1/memories",
        headers={
            "Authorization": f"Bearer {tenant_a['writer_key']}",
            "Idempotency-Key": "req-001",
        },
        json={**base_payload, "content": "Fresh content after expiry"},
    )
    assert reused.status_code == 201
    assert reused.json()["id"] != r1.json()["id"]


async def test_memory_reads_updates_concurrency_and_deletion(
    batch4_env: tuple[httpx.AsyncClient, AsyncSession, Settings, FakeEmbeddingProvider],
) -> None:
    client, db_session, settings, fake_embedder = batch4_env
    tenant_a = await _setup_tenant(client, settings, email="crud-a@example.com")

    async with httpx.AsyncClient(
        transport=client._transport, base_url="http://testserver"
    ) as client_b:
        tenant_b = await _setup_tenant(client_b, settings, email="crud-b@example.com")

    # Seed memories for cust_1 and cust_2, plus an expiring-soon memory
    soon_expiry = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    later_expiry = (datetime.now(UTC) + timedelta(days=30)).isoformat()

    m1 = (
        await client.post(
            "/v1/memories",
            headers={"Authorization": f"Bearer {tenant_a['writer_key']}"},
            json={
                "namespace_id": tenant_a["ns_primary"]["id"],
                "subject_id": "cust_1",
                "content": "Cust 1 likes dark mode",
                "tags": ["ui", "prefs"],
                "expires_at": soon_expiry,
            },
        )
    ).json()
    m2 = (
        await client.post(
            "/v1/memories",
            headers={"Authorization": f"Bearer {tenant_a['writer_key']}"},
            json={
                "namespace_id": tenant_a["ns_primary"]["id"],
                "subject_id": "cust_1",
                "content": "Cust 1 prefers email alerts",
                "tags": ["alerts", "prefs"],
                "expires_at": later_expiry,
            },
        )
    ).json()
    m3 = (
        await client.post(
            "/v1/memories",
            headers={"Authorization": f"Bearer {tenant_a['writer_key']}"},
            json={
                "namespace_id": tenant_a["ns_primary"]["id"],
                "subject_id": "cust_2",
                "content": "Cust 2 prefers phone calls",
                "tags": ["alerts"],
            },
        )
    ).json()

    # Cross-tenant isolation: Tenant B cannot list, get, patch, or delete Tenant A memories
    assert (
        await client.get(
            "/v1/memories",
            headers={"Authorization": f"Bearer {tenant_b['writer_key']}"},
        )
    ).json()["total"] == 0
    assert (
        await client.get(
            f"/v1/memories?namespace_id={tenant_a['ns_primary']['id']}",
            headers={"Authorization": f"Bearer {tenant_b['writer_key']}"},
        )
    ).status_code == 404
    assert (
        await client.get(
            f"/v1/memories/{m1['id']}",
            headers={"Authorization": f"Bearer {tenant_b['writer_key']}"},
        )
    ).status_code == 404
    assert (
        await client.patch(
            f"/v1/memories/{m1['id']}",
            headers={"Authorization": f"Bearer {tenant_b['writer_key']}"},
            json={"content": "Hijacked"},
        )
    ).status_code == 404
    assert (
        await client.delete(
            f"/v1/memories/{m1['id']}",
            headers={"Authorization": f"Bearer {tenant_b['writer_key']}"},
        )
    ).status_code == 404

    # Read-only agent restricted from unassigned namespace, allowed on primary
    assert (
        await client.get(
            f"/v1/memories?namespace_id={tenant_a['ns_restricted']['id']}",
            headers={"Authorization": f"Bearer {tenant_a['readonly_key']}"},
        )
    ).status_code == 403

    # Subject isolation + tag filtering + expires_before + pagination
    cust1_list = await client.get(
        f"/v1/memories?namespace_id={tenant_a['ns_primary']['id']}&subject_id=cust_1",
        headers={"Authorization": f"Bearer {tenant_a['readonly_key']}"},
    )
    assert cust1_list.status_code == 200
    assert cust1_list.json()["total"] == 2
    assert {item["id"] for item in cust1_list.json()["items"]} == {m1["id"], m2["id"]}

    tag_filtered = await client.get(
        "/v1/memories?tags=alerts&tags=prefs",
        headers={"Authorization": f"Bearer {tenant_a['readonly_key']}"},
    )
    assert [item["id"] for item in tag_filtered.json()["items"]] == [m2["id"]]

    expiring_soon = await client.get(
        "/v1/memories",
        params={"expires_before": (datetime.now(UTC) + timedelta(hours=2)).isoformat()},
        headers={"Authorization": f"Bearer {tenant_a['readonly_key']}"},
    )
    assert expiring_soon.status_code == 200, expiring_soon.text
    assert [item["id"] for item in expiring_soon.json()["items"]] == [m1["id"]]

    # created_after / created_before filters and naive query timestamp rejection
    future_created = await client.get(
        "/v1/memories",
        params={"created_after": (datetime.now(UTC) + timedelta(minutes=5)).isoformat()},
        headers={"Authorization": f"Bearer {tenant_a['readonly_key']}"},
    )
    assert future_created.status_code == 200
    assert future_created.json()["total"] == 0

    past_window = await client.get(
        "/v1/memories",
        params={
            "created_after": (datetime.now(UTC) - timedelta(minutes=5)).isoformat(),
            "created_before": (datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
        },
        headers={"Authorization": f"Bearer {tenant_a['readonly_key']}"},
    )
    assert past_window.status_code == 200
    assert past_window.json()["total"] == 3

    naive_filter = await client.get(
        "/v1/memories",
        params={"created_after": "2026-01-01T00:00:00"},
        headers={"Authorization": f"Bearer {tenant_a['readonly_key']}"},
    )
    assert naive_filter.status_code == 422

    page1 = await client.get(
        "/v1/memories?limit=2&offset=0",
        headers={"Authorization": f"Bearer {tenant_a['readonly_key']}"},
    )
    page2 = await client.get(
        "/v1/memories?limit=2&offset=2",
        headers={"Authorization": f"Bearer {tenant_a['readonly_key']}"},
    )
    assert page1.json()["total"] == 3
    assert page1.json()["has_more"] is True
    assert len(page1.json()["items"]) == 2
    assert page2.json()["has_more"] is False
    assert [item["id"] for item in page1.json()["items"] + page2.json()["items"]] == [
        m3["id"],
        m2["id"],
        m1["id"],
    ]

    # Expired memory excluded from normal reads and returns 404 on GET
    m3_orm = await db_session.get(Memory, uuid.UUID(m3["id"]))
    assert m3_orm is not None
    m3_orm.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    await db_session.commit()

    assert (
        await client.get(
            f"/v1/memories/{m3['id']}",
            headers={"Authorization": f"Bearer {tenant_a['readonly_key']}"},
        )
    ).status_code == 404
    after_expire_list = await client.get(
        "/v1/memories",
        headers={"Authorization": f"Bearer {tenant_a['readonly_key']}"},
    )
    assert after_expire_list.json()["total"] == 2

    # Updates: metadata-only does NOT re-embed; content change DOES re-embed
    embed_count_before = len(fake_embedder.calls)
    orig_emb = await db_session.scalar(
        select(MemoryEmbedding).where(MemoryEmbedding.memory_id == uuid.UUID(m1["id"]))
    )
    assert orig_emb is not None
    orig_vec_first = orig_emb.embedding[0]

    meta_patch = await client.patch(
        f"/v1/memories/{m1['id']}",
        headers={"Authorization": f"Bearer {tenant_a['writer_key']}"},
        json={
            "metadata": {"source": "profile", "verified": True},
            "tags": ["ui", "updated"],
            "expires_at": None,
        },
    )
    assert meta_patch.status_code == 200
    assert meta_patch.json()["expires_at"] is None
    assert meta_patch.json()["version"] == 2
    assert len(fake_embedder.calls) == embed_count_before

    # Read-only agent cannot PATCH
    assert (
        await client.patch(
            f"/v1/memories/{m1['id']}",
            headers={"Authorization": f"Bearer {tenant_a['readonly_key']}"},
            json={"tags": ["blocked"]},
        )
    ).status_code == 403

    # Invalid / empty / immutable-field patches rejected (422)
    for bad_patch in (
        {},
        {"content": None},
        {"namespace_id": tenant_a["ns_restricted"]["id"]},
        {"application_id": tenant_b["app"]["id"]},
        {"created_by_agent_id": tenant_b["writer_agent"]["id"]},
    ):
        assert (
            await client.patch(
                f"/v1/memories/{m1['id']}",
                headers={"Authorization": f"Bearer {tenant_a['writer_key']}"},
                json=bad_patch,
            )
        ).status_code == 422

    # Content change regenerates embedding and increments version
    content_patch = await client.patch(
        f"/v1/memories/{m1['id']}",
        headers={"Authorization": f"Bearer {tenant_a['writer_key']}"},
        json={"content": "Cust 1 strongly prefers high-contrast dark mode!"},
    )
    assert content_patch.status_code == 200
    assert content_patch.json()["version"] == 3
    assert len(fake_embedder.calls) == embed_count_before + 1

    db_session.expire_all()
    updated_emb = await db_session.scalar(
        select(MemoryEmbedding).where(MemoryEmbedding.memory_id == uuid.UUID(m1["id"]))
    )
    assert updated_emb is not None
    assert updated_emb.embedding[0] != orig_vec_first

    # Optimistic locking expected_version conflict -> 409
    stale_patch = await client.patch(
        f"/v1/memories/{m1['id']}",
        headers={"Authorization": f"Bearer {tenant_a['writer_key']}"},
        json={"importance_score": 0.99, "expected_version": 2},
    )
    assert stale_patch.status_code == 409

    # Concurrent updates serialize cleanly without losing independent fields
    p_tags, p_score = await asyncio.gather(
        client.patch(
            f"/v1/memories/{m1['id']}",
            headers={"Authorization": f"Bearer {tenant_a['writer_key']}"},
            json={"tags": ["final-tag"]},
        ),
        client.patch(
            f"/v1/memories/{m1['id']}",
            headers={"Authorization": f"Bearer {tenant_a['writer_key']}"},
            json={"importance_score": 0.95},
        ),
    )
    assert p_tags.status_code == 200
    assert p_score.status_code == 200
    final_get = (
        await client.get(
            f"/v1/memories/{m1['id']}",
            headers={"Authorization": f"Bearer {tenant_a['readonly_key']}"},
        )
    ).json()
    assert final_get["tags"] == ["final-tag"]
    assert final_get["importance_score"] == 0.95
    assert final_get["version"] == 5

    # Deletion requires explicit can_delete permission and cascades embeddings
    assert (
        await client.delete(
            f"/v1/memories/{m1['id']}",
            headers={"Authorization": f"Bearer {tenant_a['readonly_key']}"},
        )
    ).status_code == 403

    del_resp = await client.delete(
        f"/v1/memories/{m1['id']}",
        headers={"Authorization": f"Bearer {tenant_a['writer_key']}"},
    )
    assert del_resp.status_code == 204
    assert (
        await client.get(
            f"/v1/memories/{m1['id']}",
            headers={"Authorization": f"Bearer {tenant_a['readonly_key']}"},
        )
    ).status_code == 404
    db_session.expire_all()
    assert await db_session.get(Memory, uuid.UUID(m1["id"])) is None
    assert (
        await db_session.scalar(
            select(MemoryEmbedding).where(MemoryEmbedding.memory_id == uuid.UUID(m1["id"]))
        )
    ) is None

    # Verify usage logs captured machine /v1/memories calls
    usage_paths = (
        await db_session.scalars(
            select(ApiUsageLog.path).where(
                ApiUsageLog.agent_id == uuid.UUID(tenant_a["writer_agent"]["id"])
            )
        )
    ).all()
    assert "/v1/memories" in usage_paths
