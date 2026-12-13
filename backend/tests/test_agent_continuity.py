"""Tests for agent continuity: project ensure/get-or-create, machine namespace
discovery, session briefing, developer-mode shared memory, and write dedupe."""

import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from alembic.config import Config
from sqlalchemy import create_engine, func, select, text

from alembic import command
from app.core.config import Settings, get_settings
from app.main import create_app
from app.models.agent import Agent
from app.models.memory import Memory
from tests.conftest import ensure_isolated_test_database_exists, get_isolated_test_database_url
from tests.test_mcp import (
    FakeEmbeddingProvider,
    _call_tool,
    _configure_api_key,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]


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
async def env(
    test_db_url: str,
) -> AsyncIterator[tuple[httpx.AsyncClient, Settings, object]]:
    """Same isolated app/Lifespan shape as the MCP test environment."""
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
        MCP_PUBLIC_URL="https://contextvault.example.test/mcp",
        API_KEY_PEPPER="continuity-test-pepper-at-least-32-chars",
        JWT_SECRET_KEY="continuity-test-jwt-secret-at-least-32-chars!",
        AGENT_RATE_LIMIT_ENABLED=False,
    )
    application = create_app(settings)
    async with application.router.lifespan_context(application):
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            yield client, settings, application


def _machine(api_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"}


@pytest.mark.asyncio
async def test_ensure_project_resolves_by_external_ref_slug_and_name(
    env: tuple[httpx.AsyncClient, Settings, object],
) -> None:
    client, settings, application = env
    application.state.embedding_provider = FakeEmbeddingProvider()
    key_id, api_key, _ns, _agent, csrf = await _configure_api_key(
        client, settings, email="ensure@example.test"
    )
    assert (
        await client.patch(
            f"/v1/keys/{key_id}/mcp-mode",
            headers={settings.CSRF_HEADER_NAME: csrf},
            json={"mcp_mode": "developer"},
        )
    ).status_code == 200

    ref = "git@github.com:org/continuity-repo.git"
    first = await client.post(
        "/v1/projects/ensure",
        headers=_machine(api_key),
        json={"name": "Continuity Repo", "external_ref": ref},
    )
    assert first.status_code == 200, first.text
    assert first.json()["created"] is True
    project = first.json()["project"]
    assert project["slug"] == "continuity-repo"
    assert project["external_ref"] == ref
    pid = project["id"]

    # Same external_ref with a different display name resolves to the same project.
    second = await client.post(
        "/v1/projects/ensure",
        headers=_machine(api_key),
        json={"name": "Renamed Display", "external_ref": ref},
    )
    assert second.status_code == 200, second.text
    assert second.json()["created"] is False
    assert second.json()["project"]["id"] == pid

    # Slug resolution also converges.
    by_slug = await client.post(
        "/v1/projects/ensure",
        headers=_machine(api_key),
        json={"name": "Anything", "slug": "continuity-repo"},
    )
    assert by_slug.json()["created"] is False
    assert by_slug.json()["project"]["id"] == pid

    # Name resolution converges as well.
    by_name = await client.post(
        "/v1/projects/ensure",
        headers=_machine(api_key),
        json={"name": "Continuity Repo"},
    )
    assert by_name.json()["created"] is False
    assert by_name.json()["project"]["id"] == pid

    # A fresh ref creates a second project.
    other = await client.post(
        "/v1/projects/ensure",
        headers=_machine(api_key),
        json={"name": "Other Repo", "external_ref": "git@github.com:org/other.git"},
    )
    assert other.json()["created"] is True
    assert other.json()["project"]["id"] != pid


@pytest.mark.asyncio
async def test_agent_namespaces_endpoint_and_session_briefing(
    env: tuple[httpx.AsyncClient, Settings, object],
) -> None:
    client, settings, application = env
    application.state.embedding_provider = FakeEmbeddingProvider()
    key_id, api_key, namespace_id, _agent, csrf = await _configure_api_key(
        client, settings, email="briefing@example.test"
    )
    assert (
        await client.patch(
            f"/v1/keys/{key_id}/mcp-mode",
            headers={settings.CSRF_HEADER_NAME: csrf},
            json={"mcp_mode": "developer"},
        )
    ).status_code == 200

    # Machine-facing namespace discovery returns permission flags.
    namespaces = await client.get("/v1/namespaces", headers=_machine(api_key))
    assert namespaces.status_code == 200, namespaces.text
    items = {ns["id"]: ns for ns in namespaces.json()["items"]}
    assert namespace_id in items
    assert items[namespace_id]["can_read"] is True
    assert items[namespace_id]["can_write"] is True

    # Create a project, write a memory into its namespace via REST.
    project = (
        await client.post(
            "/v1/projects/ensure",
            headers=_machine(api_key),
            json={"name": "Briefing Project", "external_ref": "ref-briefing"},
        )
    ).json()["project"]
    memory = await client.post(
        "/v1/memories",
        headers=_machine(api_key),
        json={
            "namespace_id": project["namespace_id"],
            "content": "deploys run on fridays only",
        },
    )
    assert memory.status_code == 201, memory.text

    # Briefing resolves the project by slug and returns state + the memory.
    briefing = await client.get(
        "/v1/session/briefing?project_ref=briefing-project&memory_limit=5",
        headers=_machine(api_key),
    )
    assert briefing.status_code == 200, briefing.text
    body = briefing.json()
    assert body["project"]["project"]["id"] == project["id"]
    assert body["project"]["state"]["version"] == 1
    assert body["memories"]["total"] == 1
    assert body["memories"]["items"][0]["content"] == "deploys run on fridays only"

    # Without a project ref, memories come from all readable namespaces.
    all_memories = await client.get(
        "/v1/session/briefing", headers=_machine(api_key)
    )
    assert all_memories.status_code == 200
    assert all_memories.json()["project"] is None
    assert all_memories.json()["memories"]["total"] >= 1

    # Unknown project refs return 404.
    missing = await client.get(
        "/v1/session/briefing?project_ref=nope", headers=_machine(api_key)
    )
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_mcp_get_or_create_project_and_session_briefing(
    env: tuple[httpx.AsyncClient, Settings, object],
) -> None:
    client, settings, application = env
    application.state.embedding_provider = FakeEmbeddingProvider()
    key_id, api_key, _ns, _agent, csrf = await _configure_api_key(
        client, settings, email="mcp-ensure@example.test"
    )
    assert (
        await client.patch(
            f"/v1/keys/{key_id}/mcp-mode",
            headers={settings.CSRF_HEADER_NAME: csrf},
            json={"mcp_mode": "developer"},
        )
    ).status_code == 200

    created = await _call_tool(
        client,
        api_key,
        request_id=1,
        name="get_or_create_project",
        arguments={
            "name": "Shared Repo",
            "external_ref": "git@github.com:org/shared.git",
        },
    )
    assert created["isError"] is False
    assert created["structuredContent"]["created"] is True
    project_id = created["structuredContent"]["project"]["id"]

    again = await _call_tool(
        client,
        api_key,
        request_id=2,
        name="get_or_create_project",
        arguments={
            "name": "Shared Repo Renamed",
            "external_ref": "git@github.com:org/shared.git",
        },
    )
    assert again["isError"] is False
    assert again["structuredContent"]["created"] is False
    assert again["structuredContent"]["project"]["id"] == project_id

    briefing = await _call_tool(
        client,
        api_key,
        request_id=3,
        name="session_briefing",
        arguments={"project_ref": "git@github.com:org/shared.git"},
    )
    assert briefing["isError"] is False
    content = briefing["structuredContent"]
    assert content["project"]["project"]["id"] == project_id
    assert content["memories"]["items"] == []

    # Briefing without a project still returns memories.
    plain = await _call_tool(
        client, api_key, request_id=4, name="session_briefing", arguments={}
    )
    assert plain["isError"] is False
    assert plain["structuredContent"]["project"] is None


@pytest.mark.asyncio
async def test_developer_mode_memories_are_shared_across_agents(
    env: tuple[httpx.AsyncClient, Settings, object],
) -> None:
    """Two developer-mode agents on one namespace see each other's memories."""
    client, settings, application = env
    application.state.embedding_provider = FakeEmbeddingProvider()

    # Agent A: key + developer mode.
    key_a_id, key_a, namespace_id, agent_a_id, csrf_a = await _configure_api_key(
        client, settings, email="shared-a@example.test"
    )
    assert (
        await client.patch(
            f"/v1/keys/{key_a_id}/mcp-mode",
            headers={settings.CSRF_HEADER_NAME: csrf_a},
            json={"mcp_mode": "developer"},
        )
    ).status_code == 200

    # Agent B in the SAME application, granted the same namespace.
    app_id = await _app_id_for_agent(application, agent_a_id)
    agent_b = await client.post(
        f"/v1/apps/{app_id}/agents",
        headers={settings.CSRF_HEADER_NAME: csrf_a},
        json={"name": "agent-b"},
    )
    assert agent_b.status_code == 201, agent_b.text
    agent_b_id = agent_b.json()["id"]
    key_b = await client.post(
        f"/v1/agents/{agent_b_id}/keys",
        headers={settings.CSRF_HEADER_NAME: csrf_a},
        json={"name": "key-b"},
    )
    assert key_b.status_code == 201, key_b.text
    key_b_id = key_b.json()["id"]
    raw_b = key_b.json()["api_key"]
    grant = await client.put(
        f"/v1/agents/{agent_b_id}/namespaces/{namespace_id}/permissions",
        headers={settings.CSRF_HEADER_NAME: csrf_a},
        json={"can_read": True, "can_write": True, "can_delete": False},
    )
    assert grant.status_code == 200, grant.text
    assert (
        await client.patch(
            f"/v1/keys/{key_b_id}/mcp-mode",
            headers={settings.CSRF_HEADER_NAME: csrf_a},
            json={"mcp_mode": "developer"},
        )
    ).status_code == 200

    # Agent A writes a shared memory.
    written = await _call_tool(
        client,
        key_a,
        request_id=1,
        name="create_memory",
        arguments={"namespace_id": namespace_id, "content": "shared project fact"},
    )
    assert written["isError"] is False
    memory_id = written["structuredContent"]["id"]

    async with application.state.session_factory() as db:
        row = await db.get(Memory, uuid.UUID(memory_id))
        assert row is not None
        assert row.subject_id is None
        assert row.created_by_agent_id == uuid.UUID(agent_a_id)

    # Agent B reads it — the core cross-agent sharing guarantee.
    fetched = await _call_tool(
        client,
        raw_b,
        request_id=2,
        name="get_memory",
        arguments={"memory_id": memory_id},
    )
    assert fetched["isError"] is False
    assert fetched["structuredContent"]["content"] == "shared project fact"

    searched = await _call_tool(
        client,
        raw_b,
        request_id=3,
        name="search_memories",
        arguments={"query": "shared project fact"},
    )
    assert searched["isError"] is False
    assert len(searched["structuredContent"]["items"]) == 1


async def _app_id_for_agent(application: object, agent_id: str) -> str:
    async with application.state.session_factory() as db:
        app_id = await db.scalar(
            select(Agent.application_id).where(Agent.id == uuid.UUID(agent_id))
        )
    assert app_id is not None
    return str(app_id)


@pytest.mark.asyncio
async def test_write_time_dedupe_returns_existing_memory(
    env: tuple[httpx.AsyncClient, Settings, object],
) -> None:
    client, settings, application = env

    class ConstantEmbeddingProvider:
        provider_name = "openai"
        model_name = "text-embedding-3-small"
        model_version = "1"
        dimensions = 1536

        async def embed_text(self, text_value: str, *, task_type: str = "document"):
            del text_value, task_type
            return [1.0, *([0.0] * (self.dimensions - 1))]

    application.state.embedding_provider = ConstantEmbeddingProvider()
    key_id, api_key, namespace_id, _agent, csrf = await _configure_api_key(
        client, settings, email="dedupe@example.test"
    )
    assert (
        await client.patch(
            f"/v1/keys/{key_id}/mcp-mode",
            headers={settings.CSRF_HEADER_NAME: csrf},
            json={"mcp_mode": "developer"},
        )
    ).status_code == 200

    # Enable dedupe for this app instance's settings object.
    object.__setattr__(settings, "MEMORY_DEDUPE_SIMILARITY", 0.95)

    first = await client.post(
        "/v1/memories",
        headers=_machine(api_key),
        json={"namespace_id": namespace_id, "content": "first memory"},
    )
    assert first.status_code == 201, first.text
    assert first.json()["deduplicated"] is False

    second = await client.post(
        "/v1/memories",
        headers=_machine(api_key),
        json={"namespace_id": namespace_id, "content": "second memory"},
    )
    assert second.status_code == 201, second.text
    assert second.json()["deduplicated"] is True
    assert second.json()["id"] == first.json()["id"]

    async with application.state.session_factory() as db:
        count = await db.scalar(
            select(func.count(Memory.id)).where(
                Memory.namespace_id == uuid.UUID(namespace_id)
            )
        )
    assert count == 1
