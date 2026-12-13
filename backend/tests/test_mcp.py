import asyncio
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import httpx
import jwt
import pytest
from alembic.config import Config
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import create_engine, select, text

from alembic import command
from app.core.config import Settings, get_settings
from app.main import create_app
from app.models.agent import Agent, AgentNamespacePermission, ApiKey
from app.models.mcp_integration import McpIntegration, McpIntegrationNamespace
from app.models.memory import Memory
from app.models.project import Project, ProjectState
from app.models.user import Application, User
from app.services.mcp_identity import (
    ExternalJwtVerifier,
    McpIdentityMiddleware,
    _stable_subject_id,
)
from tests.conftest import ensure_isolated_test_database_exists, get_isolated_test_database_url

BACKEND_DIR = Path(__file__).resolve().parents[1]
ISSUER = "https://identity.example.test"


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


@asynccontextmanager
async def _mcp_env(test_db_url: str) -> AsyncIterator[tuple[httpx.AsyncClient, Settings, object]]:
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
        API_KEY_PEPPER="mcp-test-pepper-at-least-32-characters",
        JWT_SECRET_KEY="mcp-test-jwt-secret-at-least-32-characters!",
        AGENT_RATE_LIMIT_ENABLED=False,
    )
    application = create_app(settings)
    started = asyncio.Event()
    stop = asyncio.Event()

    async def run_application_lifespan() -> None:
        async with application.router.lifespan_context(application):
            started.set()
            await stop.wait()

    lifespan_task = asyncio.create_task(run_application_lifespan())
    await started.wait()
    try:
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client, settings, application
    finally:
        stop.set()
        await lifespan_task


@pytest.fixture
async def mcp_env(test_db_url: str) -> AsyncIterator[tuple[httpx.AsyncClient, Settings, object]]:
    async with _mcp_env(test_db_url) as result:
        yield result


async def _configure_integration(
    client: httpx.AsyncClient,
    settings: Settings,
    *,
    email: str,
) -> tuple[str, str, str]:
    registered = await client.post(
        "/v1/auth/register",
        json={
            "email": email.replace("example.test", "example.com"),
            "password": "StrongPassword123!",
        },
    )
    assert registered.status_code == 201, registered.text
    csrf = registered.json()["csrf_token"]
    csrf_headers = {settings.CSRF_HEADER_NAME: csrf}
    application = await client.post("/v1/apps", headers=csrf_headers, json={"name": "MCP app"})
    assert application.status_code == 201, application.text
    app_id = application.json()["id"]
    agent = await client.post(
        f"/v1/apps/{app_id}/agents",
        headers=csrf_headers,
        json={"name": "MCP agent"},
    )
    assert agent.status_code == 201, agent.text
    agent_id = agent.json()["id"]
    key = await client.post(
        f"/v1/agents/{agent_id}/keys",
        headers=csrf_headers,
        json={"name": "MCP key"},
    )
    assert key.status_code == 201, key.text
    namespace = await client.post(
        f"/v1/apps/{app_id}/namespaces",
        headers=csrf_headers,
        json={"name": "MCP private", "slug": "mcp-private"},
    )
    assert namespace.status_code == 201, namespace.text
    namespace_id = namespace.json()["id"]
    permission = await client.put(
        f"/v1/agents/{agent_id}/namespaces/{namespace_id}/permissions",
        headers=csrf_headers,
        json={"can_read": True, "can_write": True, "can_delete": True},
    )
    assert permission.status_code == 200, permission.text
    integration = await client.post(
        f"/v1/apps/{app_id}/mcp-integrations",
        headers=csrf_headers,
        json={
            "name": "Customer support",
            "agent_id": agent_id,
            "api_key_id": key.json()["id"],
            "namespace_ids": [namespace_id],
            "issuer_url": ISSUER,
            "jwks_uri": f"{ISSUER}/.well-known/jwks.json",
            "audience": settings.MCP_PUBLIC_URL,
            "required_scopes": ["memory:access"],
        },
    )
    assert integration.status_code == 201, integration.text
    return integration.json()["id"], namespace_id, agent_id


async def _configure_api_key(
    client: httpx.AsyncClient,
    settings: Settings,
    *,
    email: str,
) -> tuple[str, str, str, str, str]:
    registered = await client.post(
        "/v1/auth/register",
        json={
            "email": email.replace("example.test", "example.com"),
            "password": "StrongPassword123!",
        },
    )
    assert registered.status_code == 201, registered.text
    csrf_headers = {settings.CSRF_HEADER_NAME: registered.json()["csrf_token"]}
    application = await client.post("/v1/apps", headers=csrf_headers, json={"name": "API key MCP"})
    assert application.status_code == 201, application.text
    application_id = application.json()["id"]
    agent = await client.post(
        f"/v1/apps/{application_id}/agents", headers=csrf_headers, json={"name": "Key agent"}
    )
    assert agent.status_code == 201, agent.text
    agent_id = agent.json()["id"]
    key = await client.post(
        f"/v1/agents/{agent_id}/keys", headers=csrf_headers, json={"name": "MCP customer key"}
    )
    assert key.status_code == 201, key.text
    namespace = await client.post(
        f"/v1/apps/{application_id}/namespaces",
        headers=csrf_headers,
        json={"name": "Customer memories", "slug": "customer-memories"},
    )
    assert namespace.status_code == 201, namespace.text
    namespace_id = namespace.json()["id"]
    permission = await client.put(
        f"/v1/agents/{agent_id}/namespaces/{namespace_id}/permissions",
        headers=csrf_headers,
        json={"can_read": True, "can_write": True, "can_delete": True},
    )
    assert permission.status_code == 200, permission.text
    assert key.json()["mcp_mode"] == "customer"
    return (
        key.json()["id"],
        key.json()["api_key"],
        namespace_id,
        agent_id,
        csrf_headers[settings.CSRF_HEADER_NAME],
    )


async def _issue_subject_token(
    client: httpx.AsyncClient,
    api_key: str,
    namespace_ids: list[str],
    *,
    subject_id: str,
    operations: list[str] | None = None,
    include_shared: bool = False,
) -> str:
    payload: dict[str, object] = {
        "subject_id": subject_id,
        "namespace_ids": namespace_ids,
        "include_shared": include_shared,
    }
    if operations is not None:
        payload["operations"] = operations
    response = await client.post(
        "/v1/subject-tokens",
        headers={"Authorization": f"Bearer {api_key}"},
        json=payload,
    )
    assert response.status_code == 201, response.text
    return response.json()["subject_token"]


def _signed_token(
    private_key: rsa.RSAPrivateKey,
    *,
    subject: str = "customer-1",
    **claims: object,
) -> str:
    now = int(time.time())
    payload: dict[str, object] = {
        "iss": ISSUER,
        "sub": subject,
        "aud": "https://contextvault.example.test/mcp",
        "iat": now,
        "exp": now + 300,
        "scope": "memory:access",
    }
    payload.update(claims)
    return jwt.encode(payload, private_key, algorithm="RS256", headers={"kid": "mcp-test-key"})


class FakeEmbeddingProvider:
    provider_name = "test"
    model_name = "test-model"
    model_version = "1"
    dimensions = 1536

    async def embed_text(self, text_value: str, *, task_type: str = "document") -> list[float]:
        del text_value, task_type
        return [1.0, *([0.0] * (self.dimensions - 1))]


def _install_test_jwks(
    application: object,
    private_key: rsa.RSAPrivateKey,
    *,
    issuer: str = ISSUER,
) -> None:
    verifier: ExternalJwtVerifier = application.state.mcp_jwt_verifier
    public_jwk = jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key(), as_dict=True)
    public_jwk.update({"kid": "mcp-test-key", "alg": "RS256", "use": "sig"})
    verifier._jwks_cache[f"{issuer}/.well-known/jwks.json"] = (
        time.monotonic() + 300,
        [public_jwk],
    )


async def _rpc(
    client: httpx.AsyncClient,
    token: str,
    *,
    request_id: int,
    method: str,
    params: dict[str, object],
    extra_headers: dict[str, str] | None = None,
) -> httpx.Response:
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "MCP-Protocol-Version": "2025-11-25",
    }
    headers.update(extra_headers or {})
    return await client.post(
        "/mcp",
        headers=headers,
        json={"jsonrpc": "2.0", "id": request_id, "method": method, "params": params},
    )


async def _call_tool(
    client: httpx.AsyncClient,
    token: str,
    *,
    request_id: int,
    name: str,
    arguments: dict[str, object],
    extra_headers: dict[str, str] | None = None,
) -> dict[str, object]:
    response = await _rpc(
        client,
        token,
        request_id=request_id,
        method="tools/call",
        params={"name": name, "arguments": arguments},
        extra_headers=extra_headers,
    )
    assert response.status_code == 200, response.text
    return response.json()["result"]


@pytest.mark.asyncio
async def test_streamable_http_protocol_tools_and_authenticated_call(
    mcp_env: tuple[httpx.AsyncClient, Settings, object],
) -> None:
    client, settings, application = mcp_env
    missing_auth = await client.post("/mcp", json={})
    assert missing_auth.status_code == 401
    assert "resource_metadata=" in missing_auth.headers["www-authenticate"]

    _, namespace_id, agent_id = await _configure_integration(
        client, settings, email="mcp-user@example.test"
    )
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    _install_test_jwks(application, private_key)
    token = _signed_token(private_key, subject="customer-alice")
    bob_token = _signed_token(private_key, subject="customer-bob")
    application.state.embedding_provider = FakeEmbeddingProvider()

    initialized = await _rpc(
        client,
        token,
        request_id=1,
        method="initialize",
        params={
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "test-client", "version": "1.0"},
        },
    )
    assert initialized.status_code == 200, initialized.text
    assert initialized.json()["result"]["serverInfo"]["name"] == "ContextVault"

    tool_list = await _rpc(
        client,
        token,
        request_id=2,
        method="tools/list",
        params={},
    )
    assert tool_list.status_code == 200, tool_list.text
    names = {item["name"] for item in tool_list.json()["result"]["tools"]}
    assert names == {
        "create_memory",
        "search_memories",
        "get_memory",
        "update_memory",
        "delete_memory",
        "create_project",
        "get_or_create_project",
        "list_projects",
        "get_project_context",
        "update_project_state",
        "append_project_event",
        "session_briefing",
    }
    assert all(
        "subject_id" not in str(item["inputSchema"]) for item in tool_list.json()["result"]["tools"]
    )
    forbidden_arguments = {
        "subject_id",
        "tenant_id",
        "application_id",
        "agent_id",
        "api_key_id",
        "include_shared",
    }
    for tool in tool_list.json()["result"]["tools"]:
        assert not forbidden_arguments.intersection(tool["inputSchema"].get("properties", {}))

    result = await _rpc(
        client,
        token,
        request_id=3,
        method="tools/call",
        params={"name": "list_projects", "arguments": {"limit": 5, "offset": 0}},
    )
    assert result.status_code == 200, result.text
    assert result.json()["result"]["isError"] is False
    assert result.json()["result"]["structuredContent"]["items"] == []

    created = await _call_tool(
        client,
        token,
        request_id=4,
        name="create_memory",
        arguments={"namespace_id": namespace_id, "content": "Alice private detail"},
    )
    assert created["isError"] is False
    memory = created["structuredContent"]
    assert "subject_id" not in memory

    alice_search = await _call_tool(
        client,
        token,
        request_id=5,
        name="search_memories",
        arguments={"query": "Alice private detail", "limit": 5},
    )
    assert len(alice_search["structuredContent"]["items"]) == 1
    bob_search = await _call_tool(
        client,
        bob_token,
        request_id=6,
        name="search_memories",
        arguments={"query": "Alice private detail", "limit": 5},
    )
    assert bob_search["structuredContent"]["items"] == []
    bob_get = await _call_tool(
        client,
        bob_token,
        request_id=7,
        name="get_memory",
        arguments={"memory_id": memory["id"]},
    )
    assert bob_get["isError"] is True
    nonexistent_get = await _call_tool(
        client,
        token,
        request_id=71,
        name="get_memory",
        arguments={"memory_id": str(uuid.uuid4())},
    )
    assert nonexistent_get["isError"] is True
    assert bob_get["content"] == nonexistent_get["content"]

    forbidden_namespace = await _call_tool(
        client,
        token,
        request_id=8,
        name="create_memory",
        arguments={"namespace_id": str(uuid.uuid4()), "content": "outside allowlist"},
    )
    assert forbidden_namespace["isError"] is True

    csrf_token = client.cookies.get(settings.CSRF_COOKIE_NAME)
    permission = await client.put(
        f"/v1/agents/{agent_id}/namespaces/{namespace_id}/permissions",
        headers={settings.CSRF_HEADER_NAME: csrf_token},
        json={"can_read": False, "can_write": False, "can_delete": False},
    )
    assert permission.status_code == 200, permission.text
    revoked_search = await _call_tool(
        client,
        token,
        request_id=9,
        name="search_memories",
        arguments={"query": "Alice private detail", "limit": 5},
    )
    assert revoked_search["structuredContent"]["items"] == []

    # MCP tool schemas and runtime validation must not let callers override
    # server-derived identity or authorization context.
    forbidden = await _call_tool(
        client,
        token,
        request_id=10,
        name="create_memory",
        arguments={
            "namespace_id": namespace_id,
            "content": "must not be created",
            "subject_id": "victim",
            "tenant_id": "victim-tenant",
            "application_id": str(uuid.uuid4()),
            "agent_id": str(uuid.uuid4()),
            "api_key_id": str(uuid.uuid4()),
            "include_shared": True,
        },
    )
    assert forbidden["isError"] is True


@pytest.mark.asyncio
async def test_mcp_same_subject_isolated_across_issuers_and_tenants(
    mcp_env: tuple[httpx.AsyncClient, Settings, object],
) -> None:
    client, settings, application = mcp_env
    integration_id, namespace_id, _agent_id = await _configure_integration(
        client, settings, email="mcp-qualified@example.test"
    )
    key_a = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    key_b = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    _install_test_jwks(application, key_a)
    _install_test_jwks(application, key_b, issuer="https://identity-b.example.test")
    application.state.embedding_provider = FakeEmbeddingProvider()
    token_a = _signed_token(key_a, subject="same-subject")
    created = await _call_tool(
        client,
        token_a,
        request_id=1,
        name="create_memory",
        arguments={"namespace_id": namespace_id, "content": "issuer A private"},
    )
    assert created["isError"] is False
    issuer_a_memory_id = created["structuredContent"]["id"]

    # Change only the trusted issuer config, then show the same sub cannot read
    # the earlier principal's memory over the actual MCP transport.
    async with application.state.session_factory() as db:
        integration = await db.get(McpIntegration, uuid.UUID(integration_id))
        assert integration is not None
        integration.issuer_url = "https://identity-b.example.test"
        integration.jwks_uri = "https://identity-b.example.test/.well-known/jwks.json"
        await db.commit()
    token_b = _signed_token(
        key_b,
        subject="same-subject",
        iss="https://identity-b.example.test",
    )
    isolated = await _call_tool(
        client,
        token_b,
        request_id=2,
        name="get_memory",
        arguments={"memory_id": issuer_a_memory_id},
    )
    assert isolated["isError"] is True

    # Tenant claims only affect identity when the integration explicitly
    # configures that verified claim. Two tenant values remain distinct.
    async with application.state.session_factory() as db:
        integration = await db.get(McpIntegration, uuid.UUID(integration_id))
        assert integration is not None
        integration.subject_mapping = "issuer_tenant_subject"
        integration.tenant_claim = "org_id"
        await db.commit()
    tenant_a = _signed_token(
        key_b,
        subject="same-subject",
        iss="https://identity-b.example.test",
        org_id="tenant-a",
    )
    tenant_b = _signed_token(
        key_b,
        subject="same-subject",
        iss="https://identity-b.example.test",
        org_id="tenant-b",
    )
    tenant_memory = await _call_tool(
        client,
        tenant_a,
        request_id=3,
        name="create_memory",
        arguments={"namespace_id": namespace_id, "content": "tenant A private"},
    )
    tenant_memory_id = tenant_memory["structuredContent"]["id"]
    tenant_isolated = await _call_tool(
        client,
        tenant_b,
        request_id=4,
        name="get_memory",
        arguments={"memory_id": tenant_memory_id},
    )
    assert tenant_isolated["isError"] is True
    missing_tenant = _signed_token(
        key_b,
        subject="same-subject",
        iss="https://identity-b.example.test",
    )
    assert (
        await _rpc(client, missing_tenant, request_id=5, method="tools/list", params={})
    ).status_code == 401


@pytest.mark.asyncio
async def test_mcp_key_integration_and_agent_revocation_are_immediate(
    mcp_env: tuple[httpx.AsyncClient, Settings, object],
) -> None:
    client, settings, application = mcp_env
    integration_id, _namespace_id, agent_id = await _configure_integration(
        client, settings, email="mcp-revoke@example.test"
    )
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    _install_test_jwks(application, key)
    token = _signed_token(key)
    async with application.state.session_factory() as db:
        integration = await db.get(McpIntegration, uuid.UUID(integration_id))
        assert integration is not None
        api_key = await db.get(ApiKey, integration.api_key_id)
        assert api_key is not None
        api_key.revoked_at = datetime.now(UTC)
        await db.commit()
    denied_key = await _rpc(client, token, request_id=1, method="tools/list", params={})
    assert denied_key.status_code == 401

    # Restore the key, then disable the agent. Authentication must fail before
    # MCP dispatch; an already-issued OAuth token cannot preserve access.
    async with application.state.session_factory() as db:
        api_key = await db.get(ApiKey, integration.api_key_id)
        agent = await db.get(Agent, uuid.UUID(agent_id))
        assert api_key is not None and agent is not None
        api_key.revoked_at = None
        agent.is_active = False
        await db.commit()
    denied_agent = await _rpc(client, token, request_id=2, method="tools/list", params={})
    assert denied_agent.status_code == 401


@pytest.mark.asyncio
async def test_mcp_integration_disable_and_shared_memory_policy(
    mcp_env: tuple[httpx.AsyncClient, Settings, object],
) -> None:
    client, settings, application = mcp_env
    integration_id, namespace_id, agent_id = await _configure_integration(
        client, settings, email="mcp-sharing@example.test"
    )
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    _install_test_jwks(application, key)
    token = _signed_token(key)
    shared_id = uuid.uuid4()
    async with application.state.session_factory() as db:
        integration = await db.get(McpIntegration, uuid.UUID(integration_id))
        assert integration is not None
        # The normal MCP integration path must deny shared memory by default.
        db.add(
            Memory(
                id=shared_id,
                application_id=integration.application_id,
                namespace_id=uuid.UUID(namespace_id),
                subject_id=None,
                content="organization shared note",
                metadata_={},
                tags=[],
                importance_score=0.5,
            )
        )
        await db.commit()
    hidden = await _call_tool(
        client,
        token,
        request_id=1,
        name="get_memory",
        arguments={"memory_id": str(shared_id)},
    )
    assert hidden["isError"] is True
    async with application.state.session_factory() as db:
        integration = await db.get(McpIntegration, uuid.UUID(integration_id))
        assert integration is not None
        integration.shared_memory_read = True
        await db.commit()
    visible = await _call_tool(
        client,
        token,
        request_id=2,
        name="get_memory",
        arguments={"memory_id": str(shared_id)},
    )
    assert visible["isError"] is False
    assert visible["structuredContent"]["content"] == "organization shared note"
    shared_update = await _call_tool(
        client,
        token,
        request_id=4,
        name="update_memory",
        arguments={"memory_id": str(shared_id), "content": "attempt to write shared"},
    )
    assert shared_update["isError"] is True

    async with application.state.session_factory() as db:
        integration = await db.get(McpIntegration, uuid.UUID(integration_id))
        assert integration is not None
        integration.is_active = False
        await db.commit()
    disabled = await _rpc(client, token, request_id=3, method="tools/list", params={})
    assert disabled.status_code == 401


@pytest.mark.asyncio
async def test_mcp_project_state_concurrency_and_project_namespace_authorization(
    mcp_env: tuple[httpx.AsyncClient, Settings, object],
) -> None:
    client, settings, application = mcp_env
    _integration_id, namespace_id, agent_id = await _configure_integration(
        client, settings, email="mcp-project@example.test"
    )
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    _install_test_jwks(application, key)
    token = _signed_token(key)
    project_id = uuid.uuid4()
    async with application.state.session_factory() as db:
        # This is an explicitly shared project namespace from the integration's
        # allowlist; it is deliberately independent from a customer subject.
        app_id = await db.scalar(
            select(McpIntegration.application_id).where(McpIntegration.issuer_url == ISSUER)
        )
        assert app_id is not None
        project = Project(
            id=project_id,
            application_id=app_id,
            namespace_id=uuid.UUID(namespace_id),
            name="Shared MCP project",
            slug="shared-mcp-project",
            description="shared structured context",
            status="active",
        )
        db.add(project)
        db.add(ProjectState(project_id=project_id, objective="initial"))
        await db.commit()

    update_arguments = {
        "project_id": str(project_id),
        "state": {"objective": "winner"},
        "expected_version": 1,
    }
    first, second = await asyncio.gather(
        _call_tool(
            client,
            token,
            request_id=1,
            name="update_project_state",
            arguments=update_arguments,
        ),
        _call_tool(
            client,
            token,
            request_id=2,
            name="update_project_state",
            arguments={**update_arguments, "state": {"objective": "loser"}},
        ),
    )
    assert sum(not result["isError"] for result in (first, second)) == 1
    assert sum(result["isError"] for result in (first, second)) == 1

    current = await _call_tool(
        client,
        token,
        request_id=3,
        name="get_project_context",
        arguments={"project_id": str(project_id), "events_limit": 10},
    )
    assert current["isError"] is False
    assert current["structuredContent"]["state"]["version"] == 2
    assert len(current["structuredContent"]["recent_events"]) <= 10

    # Project context is agent-shared rather than tied to customer memory
    # subjects. Event actor identity is set by the server and system events are
    # not accepted from the MCP caller.
    second_customer = _signed_token(key, subject="another-customer")
    shared_context = await _call_tool(
        client,
        second_customer,
        request_id=5,
        name="get_project_context",
        arguments={"project_id": str(project_id)},
    )
    assert shared_context["isError"] is False
    event = await _call_tool(
        client,
        token,
        request_id=6,
        name="append_project_event",
        arguments={
            "project_id": str(project_id),
            "event_type": "note_added",
            "summary": "MCP authored note",
        },
    )
    assert event["isError"] is False
    assert event["structuredContent"]["actor_agent_id"] == agent_id
    forged_system_event = await _call_tool(
        client,
        token,
        request_id=7,
        name="append_project_event",
        arguments={"project_id": str(project_id), "event_type": "project_created"},
    )
    assert forged_system_event["isError"] is True

    # Remove the configured agent's project namespace grant; a later context
    # request must lose access immediately.
    async with application.state.session_factory() as db:
        permission = await db.scalar(
            select(AgentNamespacePermission).where(
                AgentNamespacePermission.namespace_id == uuid.UUID(namespace_id)
            )
        )
        assert permission is not None
        permission.can_read = False
        await db.commit()
    no_grant = await _call_tool(
        client,
        token,
        request_id=8,
        name="get_project_context",
        arguments={"project_id": str(project_id)},
    )
    assert no_grant["isError"] is True


@pytest.mark.asyncio
async def test_api_key_customer_mode_requires_bound_token_and_isolates_memories(
    mcp_env: tuple[httpx.AsyncClient, Settings, object],
) -> None:
    client, settings, application = mcp_env
    key_id, api_key, namespace_id, agent_id, csrf = await _configure_api_key(
        client, settings, email="mcp-key-customer@example.test"
    )
    application.state.embedding_provider = FakeEmbeddingProvider()
    absent = await _rpc(client, api_key, request_id=1, method="tools/list", params={})
    assert absent.status_code == 401

    token_a = await _issue_subject_token(
        client, api_key, [namespace_id], subject_id="customer-A", include_shared=True
    )
    token_b = await _issue_subject_token(client, api_key, [namespace_id], subject_id="customer-B")
    headers_a = {"X-Subject-Token": token_a}
    headers_b = {"X-Subject-Token": token_b}
    async with application.state.session_factory() as db:
        api_key_record = await db.get(ApiKey, uuid.UUID(key_id))
        assert api_key_record is not None
        application_id = api_key_record.application_id
    restricted_namespace = await client.post(
        f"/v1/apps/{application_id}/namespaces",
        headers={settings.CSRF_HEADER_NAME: csrf},
        json={"name": "Restricted customer memories", "slug": "restricted-mcp"},
    )
    assert restricted_namespace.status_code == 201, restricted_namespace.text
    restricted_namespace_id = restricted_namespace.json()["id"]
    permission = await client.put(
        f"/v1/agents/{agent_id}/namespaces/{restricted_namespace_id}/permissions",
        headers={settings.CSRF_HEADER_NAME: csrf},
        json={"can_read": True, "can_write": True, "can_delete": True},
    )
    assert permission.status_code == 200, permission.text
    out_of_scope = await _call_tool(
        client,
        api_key,
        request_id=32,
        name="create_memory",
        arguments={"namespace_id": restricted_namespace_id, "content": "out of token scope"},
        extra_headers=headers_a,
    )
    assert out_of_scope["isError"] is True
    memory_a = await _call_tool(
        client,
        api_key,
        request_id=2,
        name="create_memory",
        arguments={"namespace_id": namespace_id, "content": "A private coral marker"},
        extra_headers=headers_a,
    )
    memory_b = await _call_tool(
        client,
        api_key,
        request_id=3,
        name="create_memory",
        arguments={"namespace_id": namespace_id, "content": "B private violet marker"},
        extra_headers=headers_b,
    )
    assert memory_a["isError"] is False, memory_a
    assert memory_b["isError"] is False, memory_b
    memory_a_id = memory_a["structuredContent"]["id"]
    memory_b_id = memory_b["structuredContent"]["id"]

    denied_read = await _call_tool(
        client,
        api_key,
        request_id=4,
        name="get_memory",
        arguments={"memory_id": memory_b_id},
        extra_headers=headers_a,
    )
    assert denied_read["isError"] is True
    search = await _call_tool(
        client,
        api_key,
        request_id=5,
        name="search_memories",
        arguments={"query": "violet marker"},
        extra_headers=headers_a,
    )
    assert search["isError"] is False
    search_items = search["structuredContent"]["items"]
    assert all(item["id"] != memory_b_id for item in search_items)
    assert all(item["content"] != "B private violet marker" for item in search_items)
    denied_update = await _call_tool(
        client,
        api_key,
        request_id=6,
        name="update_memory",
        arguments={"memory_id": memory_b_id, "content": "A changed B's memory"},
        extra_headers=headers_a,
    )
    assert denied_update["isError"] is True
    denied_delete = await _call_tool(
        client,
        api_key,
        request_id=7,
        name="delete_memory",
        arguments={"memory_id": memory_b_id},
        extra_headers=headers_a,
    )
    assert denied_delete["isError"] is True
    own_memory = await _call_tool(
        client,
        api_key,
        request_id=8,
        name="get_memory",
        arguments={"memory_id": memory_a_id},
        extra_headers=headers_a,
    )
    assert own_memory["isError"] is False

    read_only_token = await _issue_subject_token(
        client, api_key, [namespace_id], subject_id="read-only", operations=["read"]
    )
    denied_write = await _call_tool(
        client,
        api_key,
        request_id=9,
        name="create_memory",
        arguments={"namespace_id": namespace_id, "content": "must not write"},
        extra_headers={"X-Subject-Token": read_only_token},
    )
    assert denied_write["isError"] is True

    shared_id = uuid.uuid4()
    async with application.state.session_factory() as db:
        memory = await db.get(Memory, uuid.UUID(memory_a_id))
        assert memory is not None
        db.add(
            Memory(
                id=shared_id,
                application_id=memory.application_id,
                namespace_id=uuid.UUID(namespace_id),
                subject_id=None,
                content="organization shared but hidden",
                metadata_={},
                tags=[],
                importance_score=0.5,
            )
        )
        await db.commit()
    hidden_shared = await _call_tool(
        client,
        api_key,
        request_id=10,
        name="get_memory",
        arguments={"memory_id": str(shared_id)},
        extra_headers=headers_a,
    )
    assert hidden_shared["isError"] is True

    project_calls = [
        ("create_project", {"name": "Blocked Project"}),
        ("list_projects", {}),
        ("get_project_context", {"project_id": str(uuid.uuid4())}),
        (
            "update_project_state",
            {"project_id": str(uuid.uuid4()), "state": {"objective": "x"}, "expected_version": 1},
        ),
        (
            "append_project_event",
            {"project_id": str(uuid.uuid4()), "event_type": "note_added"},
        ),
    ]
    for index, (tool_name, arguments) in enumerate(project_calls, start=11):
        result = await _call_tool(
            client,
            api_key,
            request_id=index,
            name=tool_name,
            arguments=arguments,
            extra_headers=headers_a,
        )
        assert result["isError"] is True

    expired = jwt.encode(
        {
            "iss": "contextvault",
            "typ": "cv_subject_token",
            "sub": "customer-A",
            "aid": str(memory.application_id),
            "agt": agent_id,
            "akid": key_id,
            "ns": [namespace_id],
            "ops": ["read"],
            "shared": False,
            "jti": "expired-test-token",
            "iat": int(time.time()) - 120,
            "exp": int(time.time()) - 60,
        },
        settings.effective_jwt_secret,
        algorithm="HS256",
    )
    for bad_token in ("not-a-token", expired):
        rejected = await _rpc(
            client,
            api_key,
            request_id=30,
            method="tools/list",
            params={},
            extra_headers={"X-Subject-Token": bad_token},
        )
        assert rejected.status_code == 401

    second_key = await client.post(
        f"/v1/agents/{agent_id}/keys",
        headers={settings.CSRF_HEADER_NAME: csrf},
        json={"name": "Wrong binding"},
    )
    assert second_key.status_code == 201, second_key.text
    wrong_key = await _rpc(
        client,
        second_key.json()["api_key"],
        request_id=31,
        method="tools/list",
        params={},
        extra_headers=headers_a,
    )
    assert wrong_key.status_code == 401

    async with httpx.AsyncClient(
        transport=client._transport, base_url="http://testserver"
    ) as outsider:
        registered = await outsider.post(
            "/v1/auth/register",
            json={"email": "mcp-key-outsider@example.com", "password": "StrongPassword123!"},
        )
        assert registered.status_code == 201
        denied_mode_change = await outsider.patch(
            f"/v1/keys/{key_id}/mcp-mode",
            headers={settings.CSRF_HEADER_NAME: registered.json()["csrf_token"]},
            json={"mcp_mode": "developer"},
        )
        assert denied_mode_change.status_code == 404


@pytest.mark.asyncio
async def test_api_key_developer_mode_private_subject_projects_and_owner_control(
    mcp_env: tuple[httpx.AsyncClient, Settings, object],
) -> None:
    client, settings, application = mcp_env
    key_id, api_key, namespace_id, agent_id, csrf = await _configure_api_key(
        client, settings, email="mcp-key-developer@example.test"
    )
    mode = await client.patch(
        f"/v1/keys/{key_id}/mcp-mode",
        headers={settings.CSRF_HEADER_NAME: csrf},
        json={"mcp_mode": "developer"},
    )
    assert mode.status_code == 200, mode.text
    assert mode.json()["mcp_mode"] == "developer"
    application.state.embedding_provider = FakeEmbeddingProvider()

    async with application.state.session_factory() as db:
        app_id = await db.scalar(
            select(Agent.application_id).where(Agent.id == uuid.UUID(agent_id))
        )
        project_id = uuid.uuid4()
        db.add(
            Project(
                id=project_id,
                application_id=app_id,
                namespace_id=uuid.UUID(namespace_id),
                name="Developer project",
                slug="developer-project",
                description="private developer mode context",
                status="active",
            )
        )
        db.add(ProjectState(project_id=project_id, objective="developer objective"))
        await db.commit()

    created = await _call_tool(
        client,
        api_key,
        request_id=1,
        name="create_memory",
        arguments={"namespace_id": namespace_id, "content": "developer only"},
    )
    created_id = created["structuredContent"]["id"]
    async with application.state.session_factory() as db:
        memory = await db.get(Memory, uuid.UUID(created_id))
        assert memory is not None
        # Developer-mode memories are shared (subject_id NULL) so every
        # authorized agent in the namespace can read them.
        assert memory.subject_id is None
    updated = await _call_tool(
        client,
        api_key,
        request_id=2,
        name="update_memory",
        arguments={"memory_id": created_id, "content": "developer updated"},
    )
    assert updated["isError"] is False
    deleted = await _call_tool(
        client,
        api_key,
        request_id=3,
        name="delete_memory",
        arguments={"memory_id": created_id},
    )
    assert deleted["isError"] is False
    projects = await _call_tool(client, api_key, request_id=4, name="list_projects", arguments={})
    assert projects["isError"] is False
    assert projects["structuredContent"]["total"] == 1
    project_context = await _call_tool(
        client,
        api_key,
        request_id=5,
        name="get_project_context",
        arguments={"project_id": str(project_id)},
    )
    assert project_context["isError"] is False
    state_update = await _call_tool(
        client,
        api_key,
        request_id=8,
        name="update_project_state",
        arguments={
            "project_id": str(project_id),
            "state": {"objective": "developer changed objective"},
            "expected_version": 1,
        },
    )
    assert state_update["isError"] is False
    appended = await _call_tool(
        client,
        api_key,
        request_id=9,
        name="append_project_event",
        arguments={"project_id": str(project_id), "event_type": "note_added"},
    )
    assert appended["isError"] is False

    subject_token = await _issue_subject_token(
        client, api_key, [namespace_id], subject_id="developer-customer", operations=["read"]
    )
    blocked_projects = await _call_tool(
        client,
        api_key,
        request_id=6,
        name="list_projects",
        arguments={},
        extra_headers={"X-Subject-Token": subject_token},
    )
    assert blocked_projects["isError"] is True
    invalid_token = await _rpc(
        client,
        api_key,
        request_id=7,
        method="tools/list",
        params={},
        extra_headers={"X-Subject-Token": "invalid"},
    )
    assert invalid_token.status_code == 401


@pytest.mark.asyncio
async def test_mcp_create_project_developer_mode_and_restrictions(
    mcp_env: tuple[httpx.AsyncClient, Settings, object],
) -> None:
    client, settings, application = mcp_env
    key_id, api_key, _namespace_id, _agent_id, csrf = await _configure_api_key(
        client, settings, email="mcp-create-project@example.test"
    )
    mode = await client.patch(
        f"/v1/keys/{key_id}/mcp-mode",
        headers={settings.CSRF_HEADER_NAME: csrf},
        json={"mcp_mode": "developer"},
    )
    assert mode.status_code == 200, mode.text

    created = await _call_tool(
        client,
        api_key,
        request_id=1,
        name="create_project",
        arguments={
            "name": "MCP Created Project",
            "description": "created via MCP tool",
        },
    )
    assert created["isError"] is False
    project = created["structuredContent"]
    assert project["name"] == "MCP Created Project"
    assert project["status"] == "active"
    project_id = project["id"]

    # The creating agent can immediately read the project context.
    context = await _call_tool(
        client,
        api_key,
        request_id=2,
        name="get_project_context",
        arguments={"project_id": project_id},
    )
    assert context["isError"] is False
    assert context["structuredContent"]["project"]["id"] == project_id

    # Duplicate names in the same application are rejected.
    duplicate = await _call_tool(
        client,
        api_key,
        request_id=3,
        name="create_project",
        arguments={"name": "MCP Created Project"},
    )
    assert duplicate["isError"] is True

    # Customer-scoped requests cannot create projects.
    subject_token = await _issue_subject_token(
        client,
        api_key,
        [_namespace_id],
        subject_id="create-project-customer",
        operations=["read"],
    )
    blocked = await _call_tool(
        client,
        api_key,
        request_id=4,
        name="create_project",
        arguments={"name": "Should Not Exist"},
        extra_headers={"X-Subject-Token": subject_token},
    )
    assert blocked["isError"] is True

    # OAuth integrations cannot create projects (fixed namespace allowlist).
    await _configure_integration(client, settings, email="mcp-create-integration@example.test")
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    _install_test_jwks(application, private_key)
    jwt_token = _signed_token(private_key)
    integration_result = await _call_tool(
        client,
        jwt_token,
        request_id=5,
        name="create_project",
        arguments={"name": "Integration Project"},
    )
    assert integration_result["isError"] is True


@pytest.mark.asyncio
async def test_api_key_mcp_enforces_expiry_revocation_inactive_users_and_rate_limits(
    mcp_env: tuple[httpx.AsyncClient, Settings, object],
) -> None:
    client, settings, application = mcp_env
    key_id, api_key, _namespace_id, agent_id, _csrf = await _configure_api_key(
        client, settings, email="mcp-key-lifecycle@example.test"
    )
    async with application.state.session_factory() as db:
        key = await db.get(ApiKey, uuid.UUID(key_id))
        assert key is not None
        key.revoked_at = datetime.now(UTC)
        await db.commit()
    assert (
        await _rpc(client, api_key, request_id=1, method="tools/list", params={})
    ).status_code == 401

    async with application.state.session_factory() as db:
        key = await db.get(ApiKey, uuid.UUID(key_id))
        assert key is not None
        key.revoked_at = None
        key.expires_at = datetime.now(UTC)
        await db.commit()
    assert (
        await _rpc(client, api_key, request_id=2, method="tools/list", params={})
    ).status_code == 401

    async with application.state.session_factory() as db:
        key = await db.get(ApiKey, uuid.UUID(key_id))
        agent = await db.get(Agent, uuid.UUID(agent_id))
        assert key is not None and agent is not None
        key.expires_at = None
        agent.is_active = False
        await db.commit()
    assert (
        await _rpc(client, api_key, request_id=3, method="tools/list", params={})
    ).status_code == 401

    async with application.state.session_factory() as db:
        agent = await db.get(Agent, uuid.UUID(agent_id))
        assert agent is not None
        agent.is_active = True
        key = await db.get(ApiKey, uuid.UUID(key_id))
        assert key is not None
        app_record = await db.get(Application, key.application_id)
        assert app_record is not None
        owner = await db.get(User, app_record.user_id)
        assert owner is not None
        owner.is_active = False
        await db.commit()
    assert (
        await _rpc(client, api_key, request_id=4, method="tools/list", params={})
    ).status_code == 401

    async with application.state.session_factory() as db:
        key = await db.get(ApiKey, uuid.UUID(key_id))
        assert key is not None
        app_record = await db.get(Application, key.application_id)
        assert app_record is not None
        owner = await db.get(User, app_record.user_id)
        assert owner is not None
        owner.is_active = True
        await db.commit()
    token = await _issue_subject_token(client, api_key, [_namespace_id], subject_id="rate-subject")
    settings.AGENT_RATE_LIMIT_ENABLED = True
    settings.AGENT_RATE_LIMIT_REQUESTS_PER_MINUTE = 1
    headers = {"X-Subject-Token": token}
    assert (
        await _rpc(
            client, api_key, request_id=5, method="tools/list", params={}, extra_headers=headers
        )
    ).status_code == 200
    limited = await _rpc(
        client, api_key, request_id=6, method="tools/list", params={}, extra_headers=headers
    )
    assert limited.status_code == 429


def test_subject_mapping_is_issuer_and_tenant_qualified() -> None:
    subject = "42"
    issuer_a = _stable_subject_id("https://issuer-a.example", None, subject)
    issuer_b = _stable_subject_id("https://issuer-b.example", None, subject)
    tenant_a = _stable_subject_id("https://issuer-a.example", "tenant-a", subject)
    tenant_b = _stable_subject_id("https://issuer-a.example", "tenant-b", subject)
    assert len({issuer_a, issuer_b, tenant_a, tenant_b}) == 4
    assert all(value.startswith("mcp:v1:") for value in {issuer_a, issuer_b, tenant_a, tenant_b})


@pytest.mark.asyncio
async def test_unconfigured_mcp_returns_sanitized_503_without_auth_challenge() -> None:
    called_inner = False

    async def inner_app(scope: object, receive: object, send: object) -> None:
        nonlocal called_inner
        called_inner = True

    middleware = McpIdentityMiddleware(
        inner_app,
        fastapi_app=SimpleNamespace(
            state=SimpleNamespace(settings=SimpleNamespace(MCP_PUBLIC_URL=None))
        ),
    )
    messages: list[dict[str, object]] = []

    async def receive() -> dict[str, object]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, object]) -> None:
        messages.append(message)

    await middleware(
        {"type": "http", "method": "POST", "path": "/mcp", "headers": []},
        receive,
        send,
    )
    assert not called_inner
    assert messages[0]["status"] == 503


@pytest.mark.asyncio
async def test_mcp_rejects_wrong_audience_and_missing_scope(
    mcp_env: tuple[httpx.AsyncClient, Settings, object],
) -> None:
    client, settings, application = mcp_env
    await _configure_integration(client, settings, email="mcp-invalid@example.test")
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    _install_test_jwks(application, private_key)
    wrong_audience = _signed_token(private_key, aud="https://other.example.test")
    wrong = await _rpc(
        client,
        wrong_audience,
        request_id=1,
        method="tools/list",
        params={},
    )
    assert wrong.status_code == 401

    wrong_issuer = _signed_token(private_key, iss="https://untrusted.example.test")
    issuer_response = await _rpc(
        client,
        wrong_issuer,
        request_id=11,
        method="tools/list",
        params={},
    )
    assert issuer_response.status_code == 401

    no_scope = _signed_token(private_key, scope="profile")
    denied = await _rpc(client, no_scope, request_id=2, method="tools/list", params={})
    assert denied.status_code == 403


@pytest.mark.asyncio
async def test_mcp_returns_401_for_expired_token(
    mcp_env: tuple[httpx.AsyncClient, Settings, object],
) -> None:
    client, settings, application = mcp_env
    await _configure_integration(client, settings, email="mcp-expired@example.test")
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    _install_test_jwks(application, private_key)
    now = int(time.time())
    token = _signed_token(private_key, exp=now - 60, iat=now - 120)
    response = await _rpc(client, token, request_id=1, method="tools/list", params={})
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_integration_rejects_api_key_agent_and_application_mismatches(
    mcp_env: tuple[httpx.AsyncClient, Settings, object],
) -> None:
    client, settings, application = mcp_env
    integration_id, _namespace_id, configured_agent_id = await _configure_integration(
        client, settings, email="mcp-binding@example.test"
    )
    async with application.state.session_factory() as db:
        configured = await db.get(McpIntegration, uuid.UUID(integration_id))
        assert configured is not None
        app_id = configured.application_id
        configured_namespace_ids = list(
            await db.scalars(
                select(McpIntegrationNamespace.namespace_id).where(
                    McpIntegrationNamespace.integration_id == configured.id
                )
            )
        )

    csrf = client.cookies.get(settings.CSRF_COOKIE_NAME)
    headers = {settings.CSRF_HEADER_NAME: csrf}
    other_agent = await client.post(
        f"/v1/apps/{app_id}/agents",
        headers=headers,
        json={"name": "Wrong MCP agent"},
    )
    assert other_agent.status_code == 201, other_agent.text
    other_agent_id = other_agent.json()["id"]
    other_key = await client.post(
        f"/v1/agents/{other_agent_id}/keys",
        headers=headers,
        json={"name": "Key for wrong agent"},
    )
    assert other_key.status_code == 201, other_key.text

    agent_mismatch = await client.post(
        f"/v1/apps/{app_id}/mcp-integrations",
        headers=headers,
        json={
            "name": "Wrong agent key binding",
            "agent_id": configured_agent_id,
            "api_key_id": other_key.json()["id"],
            "namespace_ids": [str(value) for value in configured_namespace_ids],
            "issuer_url": ISSUER,
            "jwks_uri": f"{ISSUER}/.well-known/jwks.json",
            "audience": settings.MCP_PUBLIC_URL,
            "required_scopes": ["memory:access"],
        },
    )
    assert agent_mismatch.status_code == 422

    other_app = await client.post(
        "/v1/apps",
        headers=headers,
        json={"name": "Other MCP application"},
    )
    assert other_app.status_code == 201, other_app.text
    other_app_id = other_app.json()["id"]
    other_app_agent = await client.post(
        f"/v1/apps/{other_app_id}/agents",
        headers=headers,
        json={"name": "Other app MCP agent"},
    )
    assert other_app_agent.status_code == 201, other_app_agent.text
    other_app_key = await client.post(
        f"/v1/agents/{other_app_agent.json()['id']}/keys",
        headers=headers,
        json={"name": "Other app key"},
    )
    assert other_app_key.status_code == 201, other_app_key.text
    application_mismatch = await client.post(
        f"/v1/apps/{app_id}/mcp-integrations",
        headers=headers,
        json={
            "name": "Wrong application key binding",
            "agent_id": configured_agent_id,
            "api_key_id": other_app_key.json()["id"],
            "namespace_ids": [str(value) for value in configured_namespace_ids],
            "issuer_url": ISSUER,
            "jwks_uri": f"{ISSUER}/.well-known/jwks.json",
            "audience": settings.MCP_PUBLIC_URL,
            "required_scopes": ["memory:access"],
        },
    )
    assert application_mismatch.status_code == 422
