import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.ext.asyncio import AsyncSession

from alembic import command
from app.core.config import Settings, get_settings
from app.core.database import create_db_engine, create_session_factory
from app.main import create_app
from app.models import Memory
from tests.conftest import (
    ensure_isolated_test_database_exists,
    get_isolated_test_database_url,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]


class FakeEmbeddingProvider:
    """Deterministic fake embedding provider for control-plane tests."""

    def __init__(self, *, dimensions: int = 1536) -> None:
        self.provider_name = "openai"
        self.model_name = "text-embedding-3-small"
        self.model_version = "1"
        self.dimensions = dimensions
        self.calls: list[str] = []

    async def embed_text(self, text_value: str, *, task_type: str = "document") -> list[float]:
        self.calls.append(text_value)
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
async def batch6_env(
    test_db_url: str,
) -> AsyncIterator[tuple[httpx.AsyncClient, AsyncSession, Settings, FakeEmbeddingProvider]]:
    """Isolated FastAPI app, PostgreSQL session, and fake embedding provider."""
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
        API_KEY_PEPPER="batch6-test-pepper-at-least-32-chars",
        AGENT_RATE_LIMIT_ENABLED=True,
        AGENT_RATE_LIMIT_REQUESTS_PER_MINUTE=200,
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
    app_name: str = "Control App",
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
    ns_secondary = (
        await client.post(
            f"/v1/apps/{app_data['id']}/namespaces",
            headers=headers,
            json={"name": "Secondary", "slug": "secondary"},
        )
    ).json()

    agent = (
        await client.post(
            f"/v1/apps/{app_data['id']}/agents",
            headers=headers,
            json={"name": "worker-agent"},
        )
    ).json()
    for ns in (ns_primary, ns_secondary):
        await client.put(
            f"/v1/agents/{agent['id']}/namespaces/{ns['id']}/permissions",
            headers=headers,
            json={"can_read": True, "can_write": True, "can_delete": True},
        )
    api_key = (
        await client.post(
            f"/v1/agents/{agent['id']}/keys",
            headers=headers,
            json={"name": "worker-key"},
        )
    ).json()["api_key"]

    return {
        "csrf": csrf,
        "headers": headers,
        "app": app_data,
        "ns_primary": ns_primary,
        "ns_secondary": ns_secondary,
        "agent": agent,
        "api_key": api_key,
    }


async def _create_memory(
    client: httpx.AsyncClient,
    api_key: str,
    *,
    namespace_id: str,
    content: str,
    subject_id: str | None = None,
    tags: list[str] | None = None,
) -> dict:
    resp = await client.post(
        "/v1/memories",
        headers={"Authorization": f"Bearer {api_key}"},
        json={
            "namespace_id": namespace_id,
            "content": content,
            "subject_id": subject_id,
            "tags": tags or [],
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def test_control_plane_requires_human_session(
    batch6_env: tuple[httpx.AsyncClient, AsyncSession, Settings, FakeEmbeddingProvider],
) -> None:
    client, _, _, _ = batch6_env
    for path in (
        "/v1/control/dashboard",
        "/v1/control/memories",
        "/v1/control/usage",
        "/v1/control/usage/summary",
    ):
        assert (await client.get(path)).status_code == 401, path
    search_resp = await client.post("/v1/control/memories/search", json={"query": "anything"})
    assert search_resp.status_code == 401


async def test_dashboard_summary_scoped_to_owner(
    batch6_env: tuple[httpx.AsyncClient, AsyncSession, Settings, FakeEmbeddingProvider],
) -> None:
    client, _, settings, _ = batch6_env
    tenant_a = await _setup_tenant(client, settings, email="dash-a@example.com")
    mem = await _create_memory(
        client,
        tenant_a["api_key"],
        namespace_id=tenant_a["ns_primary"]["id"],
        content="Dashboard scoped memory about billing invoices",
        subject_id="cust_1",
        tags=["billing"],
    )
    assert mem["id"]

    # A second user on the same app sees an empty dashboard.
    async with httpx.AsyncClient(
        transport=client._transport, base_url="http://testserver"
    ) as client_b:
        await _setup_tenant(client_b, settings, email="dash-b@example.com")
        dash_b = await client_b.get("/v1/control/dashboard")
        assert dash_b.status_code == 200
        body_b = dash_b.json()
        assert body_b["applications"] == 1
        assert body_b["namespaces"] == 2
        assert body_b["agents"] == 1
        assert body_b["active_agents"] == 1
        assert body_b["memories"] == 0
        assert body_b["recent_activity"] == []

    dash_a = await client.get("/v1/control/dashboard")
    assert dash_a.status_code == 200
    body = dash_a.json()
    assert body["applications"] == 1
    assert body["namespaces"] == 2
    assert body["agents"] == 1
    assert body["active_agents"] == 1
    assert body["memories"] == 1
    assert body["api_keys"] == 1
    # Agent API calls (memory create) produced usage activity.
    assert body["requests_24h"] >= 1
    assert body["errors_24h"] == 0
    assert body["avg_latency_ms_24h"] is not None
    assert len(body["recent_activity"]) >= 1
    first = body["recent_activity"][0]
    assert first["application_id"] == tenant_a["app"]["id"]
    assert first["application_name"] == tenant_a["app"]["name"]
    assert first["agent_name"] == "worker-agent"
    assert first["method"] == "POST"
    assert first["path"] == "/v1/memories"
    assert first["status_code"] == 201


async def test_control_memory_browse_isolation_and_filters(
    batch6_env: tuple[httpx.AsyncClient, AsyncSession, Settings, FakeEmbeddingProvider],
) -> None:
    client, db_session, settings, _ = batch6_env
    tenant_a = await _setup_tenant(client, settings, email="mem-a@example.com")

    async with httpx.AsyncClient(
        transport=client._transport, base_url="http://testserver"
    ) as client_b:
        tenant_b = await _setup_tenant(client_b, settings, email="mem-b@example.com")
        await _create_memory(
            client_b,
            tenant_b["api_key"],
            namespace_id=tenant_b["ns_primary"]["id"],
            content="Tenant B secret memory about databases",
            subject_id="cust_b",
        )

    await _create_memory(
        client,
        tenant_a["api_key"],
        namespace_id=tenant_a["ns_primary"]["id"],
        content="Tenant A memory about email preferences",
        subject_id="cust_1",
        tags=["comms"],
    )
    await _create_memory(
        client,
        tenant_a["api_key"],
        namespace_id=tenant_a["ns_secondary"]["id"],
        content="Tenant A secondary namespace record",
        subject_id="cust_2",
        tags=["infra"],
    )

    # Unfiltered browse returns only tenant A memories.
    resp = await client.get("/v1/control/memories")
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 2
    contents = {item["content"] for item in body["items"]}
    assert contents == {
        "Tenant A memory about email preferences",
        "Tenant A secondary namespace record",
    }
    for item in body["items"]:
        assert item["application_id"] == tenant_a["app"]["id"]
        assert item["application_name"] == tenant_a["app"]["name"]
        assert item["namespace_name"] in {"Primary", "Secondary"}
        assert "embedding" not in item
        assert item["is_expired"] is False
        assert item["is_archived"] is False

    # Filters: application, namespace, subject, tags.
    resp = await client.get(
        "/v1/control/memories",
        params={"application_id": tenant_a["app"]["id"], "subject_id": "cust_1"},
    )
    assert resp.status_code == 200
    assert resp.json()["total"] == 1

    resp = await client.get(
        "/v1/control/memories",
        params={"namespace_id": tenant_a["ns_secondary"]["id"]},
    )
    assert resp.status_code == 200
    assert resp.json()["total"] == 1
    assert resp.json()["items"][0]["namespace_name"] == "Secondary"

    resp = await client.get("/v1/control/memories", params={"tags": "infra"})
    assert resp.status_code == 200
    assert resp.json()["total"] == 1

    resp = await client.get("/v1/control/memories", params={"status": "expired"})
    assert resp.status_code == 200
    assert resp.json()["total"] == 0

    # Cross-tenant filters are rejected with 404 (no existence leak beyond not-found).
    resp = await client.get(
        "/v1/control/memories",
        params={"application_id": tenant_b["app"]["id"]},
    )
    assert resp.status_code == 404
    resp = await client.get(
        "/v1/control/memories",
        params={"namespace_id": tenant_b["ns_primary"]["id"]},
    )
    assert resp.status_code == 404

    # Expired memory is still browsable and flagged.
    expired = await _create_memory(
        client,
        tenant_a["api_key"],
        namespace_id=tenant_a["ns_primary"]["id"],
        content="Soon to expire memory",
    )
    orm = await db_session.get(Memory, uuid.UUID(expired["id"]))
    assert orm is not None
    orm.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    await db_session.commit()

    resp = await client.get("/v1/control/memories", params={"status": "expired"})
    assert resp.status_code == 200
    expired_items = resp.json()["items"]
    assert len(expired_items) == 1
    assert expired_items[0]["is_expired"] is True

    resp = await client.get("/v1/control/memories", params={"status": "active"})
    assert resp.status_code == 200
    assert resp.json()["total"] == 2


async def test_control_memory_search_scoped_to_owner(
    batch6_env: tuple[httpx.AsyncClient, AsyncSession, Settings, FakeEmbeddingProvider],
) -> None:
    client, _, settings, _ = batch6_env
    tenant_a = await _setup_tenant(client, settings, email="search-a@example.com")

    async with httpx.AsyncClient(
        transport=client._transport, base_url="http://testserver"
    ) as client_b:
        tenant_b = await _setup_tenant(client_b, settings, email="search-b@example.com")
        await _create_memory(
            client_b,
            tenant_b["api_key"],
            namespace_id=tenant_b["ns_primary"]["id"],
            content="email communication tenant B record",
        )

    await _create_memory(
        client,
        tenant_a["api_key"],
        namespace_id=tenant_a["ns_primary"]["id"],
        content="email communication tenant A record",
        subject_id="cust_1",
    )
    await _create_memory(
        client,
        tenant_a["api_key"],
        namespace_id=tenant_a["ns_secondary"]["id"],
        content="email communication tenant A secondary record",
    )

    resp = await client.post(
        "/v1/control/memories/search",
        json={"query": "email communication", "limit": 10},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total"] == 2
    for item in body["items"]:
        assert "embedding" not in item
        assert "content_tsv" not in item

    # Application-scoped search.
    resp = await client.post(
        "/v1/control/memories/search",
        json={
            "query": "email communication",
            "application_id": tenant_a["app"]["id"],
            "namespace_id": tenant_a["ns_primary"]["id"],
        },
    )
    assert resp.status_code == 200
    assert resp.json()["total"] == 1

    # Foreign application/namespace filters rejected.
    resp = await client.post(
        "/v1/control/memories/search",
        json={"query": "email", "application_id": tenant_b["app"]["id"]},
    )
    assert resp.status_code == 404
    resp = await client.post(
        "/v1/control/memories/search",
        json={"query": "email", "namespace_id": tenant_b["ns_primary"]["id"]},
    )
    assert resp.status_code == 404

    # A cookie-less client holding only a machine API key cannot use the
    # control-plane search endpoint.
    async with httpx.AsyncClient(
        transport=client._transport, base_url="http://testserver"
    ) as anonymous:
        resp = await anonymous.post(
            "/v1/control/memories/search",
            headers={"Authorization": f"Bearer {tenant_a['api_key']}"},
            json={"query": "email"},
        )
        assert resp.status_code == 401


async def test_control_usage_logs_and_summary(
    batch6_env: tuple[httpx.AsyncClient, AsyncSession, Settings, FakeEmbeddingProvider],
) -> None:
    client, _, settings, _ = batch6_env
    tenant_a = await _setup_tenant(client, settings, email="usage-a@example.com")

    async with httpx.AsyncClient(
        transport=client._transport, base_url="http://testserver"
    ) as client_b:
        tenant_b = await _setup_tenant(client_b, settings, email="usage-b@example.com")
        await _create_memory(
            client_b,
            tenant_b["api_key"],
            namespace_id=tenant_b["ns_primary"]["id"],
            content="tenant B usage memory",
        )

    # Generate a successful call and a failing call (404 on missing memory) for tenant A.
    await _create_memory(
        client,
        tenant_a["api_key"],
        namespace_id=tenant_a["ns_primary"]["id"],
        content="tenant A usage memory",
    )
    missing = await client.get(
        f"/v1/memories/{uuid.uuid4()}",
        headers={"Authorization": f"Bearer {tenant_a['api_key']}"},
    )
    assert missing.status_code == 404

    resp = await client.get("/v1/control/usage")
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] >= 2
    paths = {item["path"] for item in body["items"]}
    assert "/v1/memories" in paths
    for item in body["items"]:
        assert item["application_id"] == tenant_a["app"]["id"]
        assert item["application_name"] == tenant_a["app"]["name"]
        assert item["agent_name"] == "worker-agent"
        assert item["method"] in {"GET", "POST"}
        assert item["latency_ms"] >= 0

    # Status filter: only the 404 error.
    resp = await client.get("/v1/control/usage", params={"status": "404"})
    assert resp.status_code == 200
    err_body = resp.json()
    assert err_body["total"] == 1
    assert err_body["items"][0]["status_code"] == 404

    resp = await client.get("/v1/control/usage", params={"status": "error"})
    assert resp.status_code == 200
    assert resp.json()["total"] == 1

    resp = await client.get("/v1/control/usage", params={"status": "2xx"})
    assert resp.status_code == 200
    ok_body = resp.json()
    assert ok_body["total"] >= 1
    assert all(item["status_code"] < 300 for item in ok_body["items"])

    # Invalid status filter -> 422.
    resp = await client.get("/v1/control/usage", params={"status": "bogus"})
    assert resp.status_code == 422

    # Agent filter.
    resp = await client.get("/v1/control/usage", params={"agent_id": tenant_a["agent"]["id"]})
    assert resp.status_code == 200
    assert resp.json()["total"] >= 2

    # Application filter + foreign ids rejected.
    resp = await client.get("/v1/control/usage", params={"application_id": tenant_a["app"]["id"]})
    assert resp.status_code == 200
    assert resp.json()["total"] >= 2
    resp = await client.get("/v1/control/usage", params={"application_id": tenant_b["app"]["id"]})
    assert resp.status_code == 404
    resp = await client.get("/v1/control/usage", params={"agent_id": tenant_b["agent"]["id"]})
    assert resp.status_code == 404

    # Summary aggregates.
    resp = await client.get("/v1/control/usage/summary")
    assert resp.status_code == 200
    summary = resp.json()
    assert summary["total_requests"] >= 2
    assert summary["error_count"] == 1
    assert summary["avg_latency_ms"] is not None
    assert summary["avg_latency_ms"] >= 0

    resp = await client.get("/v1/control/usage/summary", params={"status": "error"})
    assert resp.status_code == 200
    err_summary = resp.json()
    assert err_summary["total_requests"] == 1
    assert err_summary["error_count"] == 1
