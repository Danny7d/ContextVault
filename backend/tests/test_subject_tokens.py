import base64
import json
import secrets
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import jwt
import pytest
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.ext.asyncio import AsyncSession

from alembic import command
from app.core.config import Settings, get_settings
from app.core.database import create_db_engine, create_session_factory
from app.main import create_app
from tests.conftest import (
    ensure_isolated_test_database_exists,
    get_isolated_test_database_url,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]

SUBJECT_TOKEN_HEADER = "X-Subject-Token"


class FakeEmbeddingProvider:
    """Deterministic fake embedding provider for PostgreSQL integration tests."""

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


@asynccontextmanager
async def _test_env(
    test_db_url: str,
    settings_overrides: dict | None = None,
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
        API_KEY_PEPPER="subject7-test-pepper-at-least-32-chars",
        JWT_SECRET_KEY="subject7-test-jwt-secret-at-least-32-chars!!",
        AGENT_RATE_LIMIT_ENABLED=True,
        AGENT_RATE_LIMIT_REQUESTS_PER_MINUTE=500,
        **(settings_overrides or {}),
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


@pytest.fixture
async def env(
    test_db_url: str,
) -> AsyncIterator[tuple[httpx.AsyncClient, AsyncSession, Settings, FakeEmbeddingProvider]]:
    """Default test app with legacy (optional) subject-token mode."""
    async with _test_env(test_db_url) as bundle:
        yield bundle


@pytest.fixture
async def strict_env(
    test_db_url: str,
) -> AsyncIterator[tuple[httpx.AsyncClient, AsyncSession, Settings, FakeEmbeddingProvider]]:
    """Test app with REQUIRE_SUBJECT_TOKEN=true enforcement enabled."""
    async with _test_env(test_db_url, {"REQUIRE_SUBJECT_TOKEN": True}) as bundle:
        yield bundle


async def _setup_tenant(
    client: httpx.AsyncClient,
    settings: Settings,
    *,
    email: str,
    primary_perms: dict | None = None,
    secondary_perms: dict | None = None,
) -> dict:
    """Register a user with one app, two namespaces, one agent, and one API key."""
    reg = await client.post(
        "/v1/auth/register",
        json={"email": email, "password": "StrongPassword123!"},
    )
    assert reg.status_code == 201, reg.text
    csrf = reg.json()["csrf_token"]
    headers = {settings.CSRF_HEADER_NAME: csrf}

    app_data = (await client.post("/v1/apps", headers=headers, json={"name": "Support App"})).json()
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
            json={"name": "support-agent"},
        )
    ).json()
    for ns, perms in (
        (ns_primary, primary_perms or {"can_read": True, "can_write": True, "can_delete": True}),
        (
            ns_secondary,
            secondary_perms or {"can_read": True, "can_write": True, "can_delete": True},
        ),
    ):
        resp = await client.put(
            f"/v1/agents/{agent['id']}/namespaces/{ns['id']}/permissions",
            headers=headers,
            json=perms,
        )
        assert resp.status_code == 200, resp.text

    key_resp = await client.post(
        f"/v1/agents/{agent['id']}/keys",
        headers=headers,
        json={"name": "backend-key"},
    )
    assert key_resp.status_code == 201, key_resp.text
    key_data = key_resp.json()

    return {
        "csrf": csrf,
        "app": app_data,
        "agent": agent,
        "api_key": key_data["api_key"],
        "api_key_id": key_data["id"],
        "ns_primary": ns_primary,
        "ns_secondary": ns_secondary,
    }


def _machine_headers(api_key: str, subject_token: str | None = None) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {api_key}"}
    if subject_token is not None:
        headers[SUBJECT_TOKEN_HEADER] = subject_token
    return headers


async def _mint_token(
    client: httpx.AsyncClient,
    api_key: str,
    *,
    subject_id: str = "cust_a",
    namespace_ids: list[str],
    operations: list[str] | None = None,
    include_shared: bool = False,
    ttl_seconds: int | None = None,
) -> httpx.Response:
    body: dict = {
        "subject_id": subject_id,
        "namespace_ids": namespace_ids,
    }
    if operations is not None:
        body["operations"] = operations
    if include_shared:
        body["include_shared"] = True
    if ttl_seconds is not None:
        body["ttl_seconds"] = ttl_seconds
    return await client.post(
        "/v1/subject-tokens",
        headers=_machine_headers(api_key),
        json=body,
    )


async def _mint_ok(
    client: httpx.AsyncClient,
    api_key: str,
    *,
    subject_id: str = "cust_a",
    namespace_ids: list[str] | None = None,
    **kwargs,
) -> dict:
    resp = await _mint_token(
        client,
        api_key,
        subject_id=subject_id,
        namespace_ids=namespace_ids or [],
        **kwargs,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _create_memory(
    client: httpx.AsyncClient,
    api_key: str,
    *,
    namespace_id: str,
    content: str,
    subject_token: str | None = None,
    subject_id: str | None = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    body: dict = {"namespace_id": namespace_id, "content": content}
    if subject_id is not None:
        body["subject_id"] = subject_id
    return await client.post(
        "/v1/memories",
        headers=headers or _machine_headers(api_key, subject_token),
        json=body,
    )


def _raw_subject_token(
    settings: Settings,
    *,
    subject_id: str = "cust_a",
    application_id: str,
    agent_id: str,
    api_key_id: str,
    namespace_ids: list[str],
    operations: list[str] | None = None,
    include_shared: bool = False,
    ttl_seconds: int = 900,
    secret: str | None = None,
    token_type: str = "cv_subject_token",
    issuer: str = "contextvault",
) -> str:
    now = datetime.now(UTC)
    claims = {
        "iss": issuer,
        "typ": token_type,
        "sub": subject_id,
        "aid": application_id,
        "agt": agent_id,
        "akid": api_key_id,
        "ns": namespace_ids,
        "ops": operations or ["read", "write", "delete"],
        "shared": include_shared,
        "jti": secrets.token_urlsafe(16),
        "iat": now,
        "exp": now + timedelta(seconds=ttl_seconds),
    }
    return jwt.encode(
        claims,
        secret if secret is not None else settings.effective_jwt_secret,
        algorithm="HS256",
    )


async def test_subject_token_issuance_success_and_validation(
    env: tuple[httpx.AsyncClient, AsyncSession, Settings, FakeEmbeddingProvider],
) -> None:
    client, _db, settings, _embedder = env
    tenant = await _setup_tenant(client, settings, email="issuer@example.com")
    api_key = tenant["api_key"]
    ns_primary = tenant["ns_primary"]["id"]

    # Successful issuance returns all scope metadata.
    resp = await _mint_token(
        client,
        api_key,
        subject_id="customer_123",
        namespace_ids=[ns_primary],
        operations=["read", "write"],
        include_shared=True,
        ttl_seconds=600,
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()
    assert data["token_type"] == "Bearer"
    assert data["subject_id"] == "customer_123"
    assert data["application_id"] == tenant["app"]["id"]
    assert data["agent_id"] == tenant["agent"]["id"]
    assert data["namespace_ids"] == [ns_primary]
    assert data["operations"] == ["read", "write"]
    assert data["include_shared"] is True
    assert data["expires_in"] == 600
    token = data["subject_token"]
    assert token.count(".") == 2
    # The application API key must never be embedded in the subject token.
    assert api_key not in token

    # Default operations are read+write when omitted.
    default_resp = await _mint_token(
        client, api_key, subject_id="cust_default", namespace_ids=[ns_primary]
    )
    assert default_resp.status_code == 201, default_resp.text
    assert default_resp.json()["operations"] == ["read", "write"]

    # Issuance requires a valid API key.
    no_auth = await client.post(
        "/v1/subject-tokens",
        json={"subject_id": "x", "namespace_ids": [ns_primary]},
    )
    assert no_auth.status_code == 401

    # Invalid subject identifiers are rejected.
    for bad_subject in ("", "   ", "a" * 256):
        bad = await _mint_token(client, api_key, subject_id=bad_subject, namespace_ids=[ns_primary])
        assert bad.status_code == 422, bad_subject

    # Nonexistent and cross-application namespaces return 404.
    missing = await _mint_token(
        client, api_key, subject_id="cust", namespace_ids=[str(uuid.uuid4())]
    )
    assert missing.status_code == 404

    other = await _setup_tenant(client, settings, email="other-issuer@example.com")
    cross_app = await _mint_token(
        client, api_key, subject_id="cust", namespace_ids=[other["ns_primary"]["id"]]
    )
    assert cross_app.status_code == 404

    # Namespaces without any agent permission are rejected.
    restricted_tenant = await _setup_tenant(
        client,
        settings,
        email="restricted-issuer@example.com",
        secondary_perms={"can_read": False, "can_write": False, "can_delete": False},
    )
    denied = await _mint_token(
        client,
        restricted_tenant["api_key"],
        subject_id="cust",
        namespace_ids=[restricted_tenant["ns_secondary"]["id"]],
    )
    assert denied.status_code == 403

    # Requested operations cannot exceed the agent's namespace permissions.
    read_only = await _setup_tenant(
        client,
        settings,
        email="readonly-issuer@example.com",
        primary_perms={"can_read": True, "can_write": False, "can_delete": False},
    )
    exceeds = await _mint_token(
        client,
        read_only["api_key"],
        subject_id="cust",
        namespace_ids=[read_only["ns_primary"]["id"]],
        operations=["read", "write"],
    )
    assert exceeds.status_code == 403

    # TTL above the configured maximum is rejected.
    too_long = await _mint_token(
        client,
        api_key,
        subject_id="cust",
        namespace_ids=[ns_primary],
        ttl_seconds=settings.SUBJECT_TOKEN_MAX_TTL_SECONDS + 1,
    )
    assert too_long.status_code == 422


async def test_multi_subject_isolation_and_direct_operations(
    env: tuple[httpx.AsyncClient, AsyncSession, Settings, FakeEmbeddingProvider],
) -> None:
    client, _db, settings, _embedder = env
    tenant = await _setup_tenant(client, settings, email="iso@example.com")
    api_key = tenant["api_key"]
    ns_id = tenant["ns_primary"]["id"]

    token_a = (
        await _mint_ok(
            client,
            api_key,
            subject_id="cust_a",
            namespace_ids=[ns_id],
            operations=["read", "write", "delete"],
        )
    )["subject_token"]
    token_b = (
        await _mint_ok(
            client,
            api_key,
            subject_id="cust_b",
            namespace_ids=[ns_id],
            operations=["read", "write", "delete"],
        )
    )["subject_token"]

    # Each customer creates memories in the same namespace via their own token.
    for subject_token, marker in ((token_a, "alpha"), (token_b, "beta")):
        for idx in range(2):
            resp = await _create_memory(
                client,
                api_key,
                namespace_id=ns_id,
                content=f"{marker} customer preference number {idx}",
                subject_token=subject_token,
            )
            assert resp.status_code == 201, resp.text
            assert resp.json()["subject_id"] == ("cust_a" if marker == "alpha" else "cust_b")

    # Listing is restricted to the token's subject, including pagination totals.
    for token, expected_subject, unexpected in (
        (token_a, "cust_a", "cust_b"),
        (token_b, "cust_b", "cust_a"),
    ):
        listing = await client.get(
            "/v1/memories",
            headers=_machine_headers(api_key, token),
        )
        assert listing.status_code == 200, listing.text
        body = listing.json()
        assert body["total"] == 2
        assert all(item["subject_id"] == expected_subject for item in body["items"])
        assert all(unexpected not in item["content"] for item in body["items"])

        paged = await client.get(
            "/v1/memories?limit=1&offset=1",
            headers=_machine_headers(api_key, token),
        )
        assert paged.status_code == 200
        assert paged.json()["total"] == 2
        assert len(paged.json()["items"]) == 1

    # A mismatched subject_id filter is rejected rather than silently applied.
    mismatch = await client.get(
        "/v1/memories?subject_id=cust_b",
        headers=_machine_headers(api_key, token_a),
    )
    assert mismatch.status_code == 403

    # Direct operations against the other customer's memory return 404 (no disclosure).
    a_memories = (
        await client.get("/v1/memories", headers=_machine_headers(api_key, token_a))
    ).json()["items"]
    victim_id = a_memories[0]["id"]

    for method, path, kwargs in (
        ("get", f"/v1/memories/{victim_id}", {}),
        ("patch", f"/v1/memories/{victim_id}", {"json": {"content": "hijacked"}}),
        ("delete", f"/v1/memories/{victim_id}", {}),
    ):
        resp = await client.request(
            method.upper(),
            path,
            headers=_machine_headers(api_key, token_b),
            **kwargs,
        )
        assert resp.status_code == 404, (method, resp.status_code, resp.text)

    # Customer A can still read/update/delete their own memory.
    own_get = await client.get(
        f"/v1/memories/{victim_id}", headers=_machine_headers(api_key, token_a)
    )
    assert own_get.status_code == 200
    own_patch = await client.patch(
        f"/v1/memories/{victim_id}",
        headers=_machine_headers(api_key, token_a),
        json={"content": "alpha customer preference updated"},
    )
    assert own_patch.status_code == 200, own_patch.text
    assert own_patch.json()["subject_id"] == "cust_a"

    # subject_id cannot be changed through an update (schema forbids the field).
    forged = await client.patch(
        f"/v1/memories/{victim_id}",
        headers=_machine_headers(api_key, token_a),
        json={"content": "still alpha", "subject_id": "cust_b"},
    )
    assert forged.status_code == 422

    own_delete = await client.delete(
        f"/v1/memories/{victim_id}", headers=_machine_headers(api_key, token_a)
    )
    assert own_delete.status_code == 204

    # Creating a memory for another subject via request body is rejected.
    spoof = await _create_memory(
        client,
        api_key,
        namespace_id=ns_id,
        content="forged subject",
        subject_token=token_a,
        subject_id="cust_b",
    )
    assert spoof.status_code == 403

    # Supplying the matching subject_id explicitly is accepted.
    matched = await _create_memory(
        client,
        api_key,
        namespace_id=ns_id,
        content="explicit matching subject",
        subject_token=token_a,
        subject_id="cust_a",
    )
    assert matched.status_code == 201, matched.text
    assert matched.json()["subject_id"] == "cust_a"


async def test_subject_token_search_and_namespace_scope(
    env: tuple[httpx.AsyncClient, AsyncSession, Settings, FakeEmbeddingProvider],
) -> None:
    client, _db, settings, _embedder = env
    tenant = await _setup_tenant(client, settings, email="search@example.com")
    api_key = tenant["api_key"]
    ns_primary = tenant["ns_primary"]["id"]
    ns_secondary = tenant["ns_secondary"]["id"]

    token_a = (await _mint_ok(client, api_key, subject_id="cust_a", namespace_ids=[ns_primary]))[
        "subject_token"
    ]
    token_b = (await _mint_ok(client, api_key, subject_id="cust_b", namespace_ids=[ns_primary]))[
        "subject_token"
    ]

    await _create_memory(
        client,
        api_key,
        namespace_id=ns_primary,
        content="cust_a prefers quarterly invoices",
        subject_token=token_a,
    )
    await _create_memory(
        client,
        api_key,
        namespace_id=ns_primary,
        content="cust_b prefers monthly invoices",
        subject_token=token_b,
    )
    # Same-subject memory in a namespace outside the token scope.
    await _create_memory(
        client,
        api_key,
        namespace_id=ns_secondary,
        content="cust_a secret in secondary namespace",
        subject_id="cust_a",
    )

    # Hybrid search returns only the caller's subject within token namespaces.
    for token, marker, other in ((token_a, "cust_a", "cust_b"), (token_b, "cust_b", "cust_a")):
        resp = await client.post(
            "/v1/memories/search",
            headers=_machine_headers(api_key, token),
            json={"query": "invoice preferences", "limit": 10},
        )
        assert resp.status_code == 200, resp.text
        items = resp.json()["items"]
        assert items, "expected at least one search hit"
        assert all(marker in item["content"] or "preference" in item["content"] for item in items)
        assert all(other not in item["content"] for item in items)
        expected_subject = "cust_a" if marker == "cust_a" else "cust_b"
        assert all(item["subject_id"] == expected_subject for item in items)

    # The secondary-namespace memory is invisible to the primary-scoped token.
    listing = await client.get(
        "/v1/memories",
        headers=_machine_headers(api_key, token_a),
    )
    assert listing.status_code == 200
    assert all("secondary" not in item["content"] for item in listing.json()["items"])

    # Search with a mismatched subject_id filter is rejected.
    bad_filter = await client.post(
        "/v1/memories/search",
        headers=_machine_headers(api_key, token_a),
        json={"query": "invoices", "subject_id": "cust_b"},
    )
    assert bad_filter.status_code == 403

    # A token scoped to both namespaces can see the secondary memory.
    token_both = (
        await _mint_ok(
            client, api_key, subject_id="cust_a", namespace_ids=[ns_primary, ns_secondary]
        )
    )["subject_token"]
    wide = await client.get("/v1/memories", headers=_machine_headers(api_key, token_both))
    assert wide.status_code == 200
    contents = [item["content"] for item in wide.json()["items"]]
    assert any("secondary namespace" in c for c in contents)
    assert not any("cust_b" in c for c in contents)


async def test_subject_token_operation_subset_enforcement(
    env: tuple[httpx.AsyncClient, AsyncSession, Settings, FakeEmbeddingProvider],
) -> None:
    client, _db, settings, _embedder = env
    tenant = await _setup_tenant(client, settings, email="ops@example.com")
    api_key = tenant["api_key"]
    ns_id = tenant["ns_primary"]["id"]

    write_only = (
        await _mint_ok(
            client,
            api_key,
            subject_id="cust_w",
            namespace_ids=[ns_id],
            operations=["write"],
        )
    )["subject_token"]

    created = await _create_memory(
        client,
        api_key,
        namespace_id=ns_id,
        content="write-only token memory",
        subject_token=write_only,
    )
    assert created.status_code == 201, created.text
    memory_id = created.json()["id"]

    # Read operations are denied for a write-only token.
    for resp in (
        await client.get("/v1/memories", headers=_machine_headers(api_key, write_only)),
        await client.get(
            f"/v1/memories/{memory_id}", headers=_machine_headers(api_key, write_only)
        ),
        await client.post(
            "/v1/memories/search",
            headers=_machine_headers(api_key, write_only),
            json={"query": "memory"},
        ),
        await client.delete(
            f"/v1/memories/{memory_id}", headers=_machine_headers(api_key, write_only)
        ),
    ):
        assert resp.status_code == 403, (resp.request.url, resp.status_code, resp.text)

    # Write is permitted: the same subject's memory can be updated.
    own_patch = await client.patch(
        f"/v1/memories/{memory_id}",
        headers=_machine_headers(api_key, write_only),
        json={"tags": ["updated"]},
    )
    assert own_patch.status_code == 200, own_patch.text


async def test_subject_token_rejection_cases(
    env: tuple[httpx.AsyncClient, AsyncSession, Settings, FakeEmbeddingProvider],
) -> None:
    client, _db, settings, _embedder = env
    tenant = await _setup_tenant(client, settings, email="reject@example.com")
    api_key = tenant["api_key"]
    ns_id = tenant["ns_primary"]["id"]

    token_data = await _mint_ok(client, api_key, subject_id="cust_a", namespace_ids=[ns_id])
    valid = token_data["subject_token"]

    def headers_for(token: str) -> dict[str, str]:
        return _machine_headers(api_key, token)

    # Garbage and malformed tokens are rejected.
    for bad in ("not-a-token", "a.b.c"):
        resp = await client.get("/v1/memories", headers=headers_for(bad))
        assert resp.status_code == 401, bad

    # Expired token minted directly with the real signing secret.
    expired = _raw_subject_token(
        settings,
        application_id=tenant["app"]["id"],
        agent_id=tenant["agent"]["id"],
        api_key_id=tenant["api_key_id"],
        namespace_ids=[ns_id],
        ttl_seconds=-10,
    )
    resp = await client.get("/v1/memories", headers=headers_for(expired))
    assert resp.status_code == 401

    # Token signed with a different secret is rejected.
    forged_sig = _raw_subject_token(
        settings,
        application_id=tenant["app"]["id"],
        agent_id=tenant["agent"]["id"],
        api_key_id=tenant["api_key_id"],
        namespace_ids=[ns_id],
        secret="wrong-secret-key-that-is-long-enough-32chars",
    )
    resp = await client.get("/v1/memories", headers=headers_for(forged_sig))
    assert resp.status_code == 401

    # Modified claims invalidate the signature.
    header_b64, payload_b64, signature = valid.split(".")
    padded = payload_b64 + "=" * (-len(payload_b64) % 4)
    claims = json.loads(base64.urlsafe_b64decode(padded))
    claims["sub"] = "cust_evil"
    tampered_payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    tampered = f"{header_b64}.{tampered_payload}.{signature}"
    resp = await client.get("/v1/memories", headers=headers_for(tampered))
    assert resp.status_code == 401

    # Wrong token type / issuer are rejected.
    wrong_type = _raw_subject_token(
        settings,
        application_id=tenant["app"]["id"],
        agent_id=tenant["agent"]["id"],
        api_key_id=tenant["api_key_id"],
        namespace_ids=[ns_id],
        token_type="access_token",
    )
    resp = await client.get("/v1/memories", headers=headers_for(wrong_type))
    assert resp.status_code == 401

    # A token minted by a different agent in the same application is also rejected.
    second_agent_resp = await client.post(
        f"/v1/apps/{tenant['app']['id']}/agents",
        headers={settings.CSRF_HEADER_NAME: tenant["csrf"]},
        json={"name": "second-agent"},
    )
    assert second_agent_resp.status_code == 201, second_agent_resp.text
    second_agent = second_agent_resp.json()
    await client.put(
        f"/v1/agents/{second_agent['id']}/namespaces/{ns_id}/permissions",
        headers={settings.CSRF_HEADER_NAME: tenant["csrf"]},
        json={"can_read": True, "can_write": True, "can_delete": True},
    )
    second_key = (
        await client.post(
            f"/v1/agents/{second_agent['id']}/keys",
            headers={settings.CSRF_HEADER_NAME: tenant["csrf"]},
            json={"name": "second-key"},
        )
    ).json()["api_key"]
    resp = await client.get("/v1/memories", headers=_machine_headers(second_key, valid))
    assert resp.status_code == 401

    # A token minted for a different application cannot be used with this API key.
    other = await _setup_tenant(client, settings, email="foreign@example.com")
    foreign_token = (
        await _mint_ok(
            client,
            other["api_key"],
            subject_id="cust_x",
            namespace_ids=[other["ns_primary"]["id"]],
        )
    )["subject_token"]
    resp = await client.get("/v1/memories", headers=headers_for(foreign_token))
    assert resp.status_code == 401


async def test_shared_memories_require_explicit_authorization(
    env: tuple[httpx.AsyncClient, AsyncSession, Settings, FakeEmbeddingProvider],
) -> None:
    client, _db, settings, _embedder = env
    tenant = await _setup_tenant(client, settings, email="shared@example.com")
    api_key = tenant["api_key"]
    ns_id = tenant["ns_primary"]["id"]

    # Application-level shared memory (subject_id NULL) created by the trusted backend.
    shared = await _create_memory(
        client,
        api_key,
        namespace_id=ns_id,
        content="Company refund policy: 30 days",
    )
    assert shared.status_code == 201, shared.text
    shared_id = shared.json()["id"]
    assert shared.json()["subject_id"] is None

    private = (await _mint_ok(client, api_key, subject_id="cust_s", namespace_ids=[ns_id]))[
        "subject_token"
    ]
    shared_token = (
        await _mint_ok(
            client,
            api_key,
            subject_id="cust_s",
            namespace_ids=[ns_id],
            include_shared=True,
        )
    )["subject_token"]

    # Without include_shared, shared memories are invisible to the subject token.
    listing = await client.get("/v1/memories", headers=_machine_headers(api_key, private))
    assert listing.status_code == 200
    assert listing.json()["total"] == 0

    search = await client.post(
        "/v1/memories/search",
        headers=_machine_headers(api_key, private),
        json={"query": "refund policy"},
    )
    assert search.status_code == 200
    assert search.json()["total"] == 0

    get_shared = await client.get(
        f"/v1/memories/{shared_id}", headers=_machine_headers(api_key, private)
    )
    assert get_shared.status_code == 404

    # With include_shared, read paths expose the shared memory.
    listing = await client.get("/v1/memories", headers=_machine_headers(api_key, shared_token))
    assert listing.status_code == 200
    assert listing.json()["total"] == 1
    assert listing.json()["items"][0]["subject_id"] is None

    get_shared = await client.get(
        f"/v1/memories/{shared_id}", headers=_machine_headers(api_key, shared_token)
    )
    assert get_shared.status_code == 200

    search = await client.post(
        "/v1/memories/search",
        headers=_machine_headers(api_key, shared_token),
        json={"query": "refund policy"},
    )
    assert search.status_code == 200
    assert search.json()["total"] >= 1

    # Shared memories are never writable or deletable through a subject token,
    # even when the token carries write+delete operations.
    full_shared_token = (
        await _mint_ok(
            client,
            api_key,
            subject_id="cust_s",
            namespace_ids=[ns_id],
            operations=["read", "write", "delete"],
            include_shared=True,
        )
    )["subject_token"]
    for resp in (
        await client.patch(
            f"/v1/memories/{shared_id}",
            headers=_machine_headers(api_key, shared_token),
            json={"content": "tampered policy"},
        ),
        await client.delete(
            f"/v1/memories/{shared_id}", headers=_machine_headers(api_key, full_shared_token)
        ),
    ):
        assert resp.status_code == 404, (resp.request.url, resp.status_code, resp.text)

    # A subject token cannot create shared memories: subject_id is always forced.
    created = await _create_memory(
        client,
        api_key,
        namespace_id=ns_id,
        content="customer note",
        subject_token=shared_token,
    )
    assert created.status_code == 201
    assert created.json()["subject_id"] == "cust_s"

    # The trusted backend retains full management of shared memories via API key alone.
    backend_patch = await client.patch(
        f"/v1/memories/{shared_id}",
        headers=_machine_headers(api_key),
        json={"content": "Company refund policy: 45 days"},
    )
    assert backend_patch.status_code == 200
    backend_delete = await client.delete(
        f"/v1/memories/{shared_id}", headers=_machine_headers(api_key)
    )
    assert backend_delete.status_code == 204


async def test_subject_token_idempotency_isolation(
    env: tuple[httpx.AsyncClient, AsyncSession, Settings, FakeEmbeddingProvider],
) -> None:
    client, _db, settings, _embedder = env
    tenant = await _setup_tenant(client, settings, email="idem@example.com")
    api_key = tenant["api_key"]
    ns_id = tenant["ns_primary"]["id"]

    token_a = (await _mint_ok(client, api_key, subject_id="cust_a", namespace_ids=[ns_id]))[
        "subject_token"
    ]
    token_b = (await _mint_ok(client, api_key, subject_id="cust_b", namespace_ids=[ns_id]))[
        "subject_token"
    ]

    body = {"namespace_id": ns_id, "content": "identical payload across subjects"}
    headers_a = {**_machine_headers(api_key, token_a), "Idempotency-Key": "shared-key-1"}
    headers_b = {**_machine_headers(api_key, token_b), "Idempotency-Key": "shared-key-1"}

    first = await client.post("/v1/memories", headers=headers_a, json=body)
    second = await client.post("/v1/memories", headers=headers_b, json=body)
    assert first.status_code == 201, first.text
    # Same key + payload but a different authenticated subject is a conflicting
    # request: it must never replay customer A's memory for customer B.
    assert second.status_code == 409, second.text

    # Replaying within the same subject still returns the original memory.
    replay = await client.post("/v1/memories", headers=headers_a, json=body)
    assert replay.status_code == 201
    assert replay.json()["id"] == first.json()["id"]
    assert replay.json()["subject_id"] == "cust_a"
    assert replay.headers.get("X-Idempotency-Replayed") == "true"


async def test_unscoped_api_key_behavior_unchanged(
    env: tuple[httpx.AsyncClient, AsyncSession, Settings, FakeEmbeddingProvider],
) -> None:
    """Regression: API-key-only requests retain trusted-backend subject filtering."""
    client, _db, settings, _embedder = env
    tenant = await _setup_tenant(client, settings, email="legacy@example.com")
    api_key = tenant["api_key"]
    ns_id = tenant["ns_primary"]["id"]

    for subject in ("cust_1", "cust_2"):
        resp = await _create_memory(
            client,
            api_key,
            namespace_id=ns_id,
            content=f"legacy {subject} note",
            subject_id=subject,
        )
        assert resp.status_code == 201, resp.text

    listing = await client.get("/v1/memories?subject_id=cust_1", headers=_machine_headers(api_key))
    assert listing.status_code == 200
    assert listing.json()["total"] == 1
    assert listing.json()["items"][0]["subject_id"] == "cust_1"

    search = await client.post(
        "/v1/memories/search",
        headers=_machine_headers(api_key),
        json={"query": "legacy cust_1", "subject_id": "cust_1"},
    )
    assert search.status_code == 200
    assert all(item["subject_id"] == "cust_1" for item in search.json()["items"])


async def test_require_subject_token_enforcement(
    strict_env: tuple[httpx.AsyncClient, AsyncSession, Settings, FakeEmbeddingProvider],
) -> None:
    """With REQUIRE_SUBJECT_TOKEN=true every memory endpoint demands a valid token."""
    client, _db, settings, _embedder = strict_env
    tenant = await _setup_tenant(client, settings, email="strict@example.com")
    api_key = tenant["api_key"]
    ns_id = tenant["ns_primary"]["id"]

    token = (await _mint_ok(client, api_key, subject_id="cust_s", namespace_ids=[ns_id]))[
        "subject_token"
    ]
    created = await _create_memory(
        client,
        api_key,
        namespace_id=ns_id,
        content="strict mode memory",
        subject_token=token,
    )
    assert created.status_code == 201, created.text
    memory_id = created.json()["id"]

    unscoped = _machine_headers(api_key)
    no_token_cases = [
        ("get", "/v1/memories", {}),
        ("post", "/v1/memories", {"json": {"namespace_id": ns_id, "content": "x"}}),
        ("post", "/v1/memories/search", {"json": {"query": "memory"}}),
        ("get", f"/v1/memories/{memory_id}", {}),
        ("patch", f"/v1/memories/{memory_id}", {"json": {"content": "y"}}),
        ("delete", f"/v1/memories/{memory_id}", {}),
    ]
    for method, path, kwargs in no_token_cases:
        resp = await client.request(method.upper(), path, headers=unscoped, **kwargs)
        assert resp.status_code == 401, (method, path, resp.status_code, resp.text)
        assert resp.json()["detail"] == "Subject token required"

    # Blank and whitespace-only headers are rejected, never treated as absent.
    for blank in ("", "   ", "\t\n"):
        headers = {**unscoped, SUBJECT_TOKEN_HEADER: blank}
        resp = await client.get("/v1/memories", headers=headers)
        assert resp.status_code == 401, repr(blank)

    # Invalid and expired tokens are rejected with no legacy fallback.
    for bad in ("not-a-token", "a.b.c"):
        resp = await client.get("/v1/memories", headers=_machine_headers(api_key, bad))
        assert resp.status_code == 401

    expired = _raw_subject_token(
        settings,
        application_id=tenant["app"]["id"],
        agent_id=tenant["agent"]["id"],
        api_key_id=tenant["api_key_id"],
        namespace_ids=[ns_id],
        ttl_seconds=-10,
    )
    resp = await client.get("/v1/memories", headers=_machine_headers(api_key, expired))
    assert resp.status_code == 401

    # A valid token works end-to-end under enforcement.
    listing = await client.get("/v1/memories", headers=_machine_headers(api_key, token))
    assert listing.status_code == 200
    assert listing.json()["total"] == 1


async def test_blank_subject_token_header_rejected_in_legacy_mode(
    env: tuple[httpx.AsyncClient, AsyncSession, Settings, FakeEmbeddingProvider],
) -> None:
    """A present-but-blank X-Subject-Token is malformed input even when optional."""
    client, _db, settings, _embedder = env
    tenant = await _setup_tenant(client, settings, email="blank@example.com")
    api_key = tenant["api_key"]

    for blank in ("", "   "):
        headers = {**_machine_headers(api_key), SUBJECT_TOKEN_HEADER: blank}
        resp = await client.get("/v1/memories", headers=headers)
        assert resp.status_code == 401, repr(blank)

    # Omitting the header entirely still uses legacy API-key access.
    resp = await client.get("/v1/memories", headers=_machine_headers(api_key))
    assert resp.status_code == 200


async def test_subject_token_bound_to_issuing_api_key(
    env: tuple[httpx.AsyncClient, AsyncSession, Settings, FakeEmbeddingProvider],
) -> None:
    client, _db, settings, _embedder = env
    tenant = await _setup_tenant(client, settings, email="bind@example.com")
    api_key = tenant["api_key"]
    ns_id = tenant["ns_primary"]["id"]
    csrf_headers = {settings.CSRF_HEADER_NAME: tenant["csrf"]}

    token = (await _mint_ok(client, api_key, subject_id="cust_k", namespace_ids=[ns_id]))[
        "subject_token"
    ]

    # Works with the issuing key.
    resp = await client.get("/v1/memories", headers=_machine_headers(api_key, token))
    assert resp.status_code == 200

    # A second API key for the SAME agent cannot reuse the token (akid mismatch).
    second_key_resp = await client.post(
        f"/v1/agents/{tenant['agent']['id']}/keys",
        headers=csrf_headers,
        json={"name": "second-backend-key"},
    )
    assert second_key_resp.status_code == 201, second_key_resp.text
    second_key = second_key_resp.json()
    resp = await client.get("/v1/memories", headers=_machine_headers(second_key["api_key"], token))
    assert resp.status_code == 401

    # Revoking the issuing key kills the token even when another same-agent key
    # is presented (the akid claim still references the revoked key).
    revoke = await client.delete(f"/v1/keys/{tenant['api_key_id']}", headers=csrf_headers)
    assert revoke.status_code == 200, revoke.text

    resp = await client.get("/v1/memories", headers=_machine_headers(api_key, token))
    assert resp.status_code == 401
    resp = await client.get("/v1/memories", headers=_machine_headers(second_key["api_key"], token))
    assert resp.status_code == 401


async def test_subject_token_operations_scope(
    env: tuple[httpx.AsyncClient, AsyncSession, Settings, FakeEmbeddingProvider],
) -> None:
    client, _db, settings, _embedder = env
    tenant = await _setup_tenant(client, settings, email="ops2@example.com")
    api_key = tenant["api_key"]
    ns_id = tenant["ns_primary"]["id"]

    # Omitted operations default to read+write (asserted in issuance test too).
    default_ops = await _mint_token(client, api_key, subject_id="cust_d", namespace_ids=[ns_id])
    assert default_ops.status_code == 201
    assert default_ops.json()["operations"] == ["read", "write"]

    # An explicitly empty operations list is rejected, never expanded to defaults.
    empty_ops = await _mint_token(
        client, api_key, subject_id="cust_d", namespace_ids=[ns_id], operations=[]
    )
    assert empty_ops.status_code == 422, empty_ops.text

    # Unknown operation names are rejected by schema validation.
    bad_ops = await _mint_token(
        client, api_key, subject_id="cust_d", namespace_ids=[ns_id], operations=["admin"]
    )
    assert bad_ops.status_code == 422, bad_ops.text

    # Read-only token: reads succeed, all writes are denied.
    read_only = (
        await _mint_ok(
            client,
            api_key,
            subject_id="cust_ro",
            namespace_ids=[ns_id],
            operations=["read"],
        )
    )["subject_token"]

    # Seed a private memory for cust_ro via trusted backend mode.
    seeded = await _create_memory(
        client,
        api_key,
        namespace_id=ns_id,
        content="read-only subject memory",
        subject_id="cust_ro",
    )
    assert seeded.status_code == 201, seeded.text
    seeded_id = seeded.json()["id"]

    assert (
        await client.get("/v1/memories", headers=_machine_headers(api_key, read_only))
    ).status_code == 200
    assert (
        await client.get(f"/v1/memories/{seeded_id}", headers=_machine_headers(api_key, read_only))
    ).status_code == 200
    assert (
        await client.post(
            "/v1/memories/search",
            headers=_machine_headers(api_key, read_only),
            json={"query": "memory"},
        )
    ).status_code == 200

    for resp in (
        await _create_memory(
            client,
            api_key,
            namespace_id=ns_id,
            content="should fail",
            subject_token=read_only,
        ),
        await client.patch(
            f"/v1/memories/{seeded_id}",
            headers=_machine_headers(api_key, read_only),
            json={"content": "nope"},
        ),
        await client.delete(
            f"/v1/memories/{seeded_id}", headers=_machine_headers(api_key, read_only)
        ),
    ):
        assert resp.status_code == 403, (resp.request.url, resp.status_code, resp.text)

    # Delete-only token: delete succeeds, reads and writes are denied.
    delete_only = (
        await _mint_ok(
            client,
            api_key,
            subject_id="cust_del",
            namespace_ids=[ns_id],
            operations=["delete"],
        )
    )["subject_token"]
    seeded_del = await _create_memory(
        client,
        api_key,
        namespace_id=ns_id,
        content="delete-only subject memory",
        subject_id="cust_del",
    )
    assert seeded_del.status_code == 201
    del_id = seeded_del.json()["id"]

    assert (
        await client.delete(
            f"/v1/memories/{del_id}", headers=_machine_headers(api_key, delete_only)
        )
    ).status_code == 204

    assert (
        await client.get("/v1/memories", headers=_machine_headers(api_key, delete_only))
    ).status_code == 403


async def test_namespace_permission_revocation_after_token_issuance(
    env: tuple[httpx.AsyncClient, AsyncSession, Settings, FakeEmbeddingProvider],
) -> None:
    """Agent namespace permissions are re-checked per request; a subject token
    can never grant more access than the agent currently has."""
    client, _db, settings, _embedder = env
    tenant = await _setup_tenant(client, settings, email="revoke@example.com")
    api_key = tenant["api_key"]
    agent_id = tenant["agent"]["id"]
    ns_id = tenant["ns_primary"]["id"]
    csrf = {settings.CSRF_HEADER_NAME: tenant["csrf"]}
    perms_url = f"/v1/agents/{agent_id}/namespaces/{ns_id}/permissions"

    token = (await _mint_ok(client, api_key, subject_id="cust_a", namespace_ids=[ns_id]))[
        "subject_token"
    ]
    created = await _create_memory(
        client,
        api_key,
        namespace_id=ns_id,
        content="permission revocation test memory",
        subject_token=token,
    )
    assert created.status_code == 201, created.text
    memory_id = created.json()["id"]

    # Reduce agent permission to read-only: token write claims must not help.
    reduce = await client.put(
        perms_url,
        headers=csrf,
        json={"can_read": True, "can_write": False, "can_delete": False},
    )
    assert reduce.status_code == 200, reduce.text

    denied_create = await _create_memory(
        client,
        api_key,
        namespace_id=ns_id,
        content="should not be writable anymore",
        subject_token=token,
    )
    assert denied_create.status_code == 403
    denied_patch = await client.patch(
        f"/v1/memories/{memory_id}",
        headers=_machine_headers(api_key, token),
        json={"content": "hijacked"},
    )
    assert denied_patch.status_code == 403
    # Read still works while can_read remains.
    assert (
        await client.get(f"/v1/memories/{memory_id}", headers=_machine_headers(api_key, token))
    ).status_code == 200

    # Full revocation: the still-valid token grants nothing in this namespace.
    revoke = await client.put(
        perms_url,
        headers=csrf,
        json={"can_read": False, "can_write": False, "can_delete": False},
    )
    assert revoke.status_code == 200, revoke.text

    # Direct access is denied outright once the agent loses read permission.
    assert (
        await client.get(f"/v1/memories/{memory_id}", headers=_machine_headers(api_key, token))
    ).status_code == 403
    listing = await client.get("/v1/memories", headers=_machine_headers(api_key, token))
    assert listing.status_code == 200
    assert all(item["id"] != memory_id for item in listing.json()["items"])
    search = await client.post(
        "/v1/memories/search",
        headers=_machine_headers(api_key, token),
        json={"query": "permission revocation", "namespace_id": ns_id},
    )
    assert search.status_code == 403


async def test_api_key_pepper_rotation_preserves_existing_keys(
    env: tuple[httpx.AsyncClient, AsyncSession, Settings, FakeEmbeddingProvider],
    test_db_url: str,
) -> None:
    """API_KEY_PEPPER_PREVIOUS keeps pre-rotation keys valid; new keys use the
    new pepper only, and old-pepper-only settings reject new keys."""
    from app.services.agent_service import create_api_key
    from app.services.machine_auth_service import (
        InvalidApiKeyError,
        authenticate_agent_api_key,
    )

    client, db, settings, _embedder = env
    tenant = await _setup_tenant(client, settings, email="pepper@example.com")
    old_raw_key = tenant["api_key"]
    old_pepper = "subject7-test-pepper-at-least-32-chars"
    new_pepper = "subject7-rotated-pepper-32-chars-unique"

    def _settings_with_pepper(*, pepper: str, previous: str | None) -> Settings:
        return Settings(
            _env_file=None,
            DATABASE_URL=test_db_url,
            ENVIRONMENT="test",
            API_KEY_PEPPER=pepper,
            API_KEY_PEPPER_PREVIOUS=previous,
            JWT_SECRET_KEY="subject7-test-jwt-secret-at-least-32-chars!!",
        )

    rotated = _settings_with_pepper(pepper=new_pepper, previous=old_pepper)
    new_only = _settings_with_pepper(pepper=new_pepper, previous=None)

    # Pre-rotation key still authenticates while the previous pepper is configured.
    _app, agent_obj, key_obj = await authenticate_agent_api_key(
        db, rotated, raw_api_key=old_raw_key
    )
    assert str(agent_obj.id) == tenant["agent"]["id"]
    assert str(key_obj.id) == tenant["api_key_id"]

    # Without the previous pepper the same key is rejected.
    with pytest.raises(InvalidApiKeyError):
        await authenticate_agent_api_key(db, new_only, raw_api_key=old_raw_key)

    # Keys issued after rotation are hashed with the new pepper: they work under
    # rotated settings but not under the old pepper alone.
    me = await client.get("/v1/auth/me")
    assert me.status_code == 200, me.text
    owner_id = uuid.UUID(me.json()["user"]["id"])
    _record, new_raw_key = await create_api_key(
        db,
        rotated,
        owner_id=owner_id,
        agent_id=uuid.UUID(tenant["agent"]["id"]),
        name="post-rotation-key",
        expires_at=None,
    )
    await authenticate_agent_api_key(db, rotated, raw_api_key=new_raw_key)
    with pytest.raises(InvalidApiKeyError):
        await authenticate_agent_api_key(db, settings, raw_api_key=new_raw_key)
