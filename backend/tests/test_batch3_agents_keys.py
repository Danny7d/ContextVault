import asyncio
import logging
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
from app.models import (
    Agent,
    AgentNamespacePermission,
    AgentRateLimitWindow,
    ApiKey,
    ApiUsageLog,
    Namespace,
)
from app.services.agent_service import NamespaceAccessDeniedError, authorize_namespace_access
from tests.conftest import (
    ensure_isolated_test_database_exists,
    get_isolated_test_database_url,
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
async def batch3_env(
    test_db_url: str,
) -> AsyncIterator[tuple[httpx.AsyncClient, AsyncSession, Settings]]:
    """Provide an isolated FastAPI client and DB session with clean tables."""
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
        SESSION_LAST_USED_TOUCH_SECONDS=0,
        API_KEY_PEPPER="test-pepper-at-least-32-characters-long",
        API_KEY_LAST_USED_TOUCH_SECONDS=60,
        AGENT_RATE_LIMIT_ENABLED=True,
        AGENT_RATE_LIMIT_REQUESTS_PER_MINUTE=20,
    )
    application = create_app(settings)

    db_engine = create_db_engine(test_db_url)
    session_factory = create_session_factory(db_engine)

    async with application.router.lifespan_context(application):
        transport = httpx.ASGITransport(app=application)
        async with (
            httpx.AsyncClient(transport=transport, base_url="http://testserver") as client,
            session_factory() as db_session,
        ):
            yield client, db_session, settings

    await db_engine.dispose()


async def _register_user_and_app(
    client: httpx.AsyncClient,
    settings: Settings,
    *,
    email: str,
    app_name: str = "Primary App",
) -> tuple[str, dict]:
    reg = await client.post(
        "/v1/auth/register",
        json={"email": email, "password": "StrongPassword123!"},
    )
    assert reg.status_code == 201, reg.text
    csrf = reg.json()["csrf_token"]

    app_resp = await client.post(
        "/v1/apps",
        headers={settings.CSRF_HEADER_NAME: csrf},
        json={"name": app_name},
    )
    assert app_resp.status_code == 201, app_resp.text
    return csrf, app_resp.json()


async def test_namespace_crud_uniqueness_and_tenant_isolation(
    batch3_env: tuple[httpx.AsyncClient, AsyncSession, Settings],
) -> None:
    client_a, db_session, settings = batch3_env
    csrf_a, app_a = await _register_user_and_app(client_a, settings, email="ns-a@example.com")

    async with httpx.AsyncClient(
        transport=client_a._transport, base_url="http://testserver"
    ) as client_b:
        csrf_b, app_b = await _register_user_and_app(client_b, settings, email="ns-b@example.com")

        # Unauthenticated request rejected
        assert (await client_a.get(f"/v1/apps/{app_a['id']}/namespaces")) is not None
        anon = httpx.AsyncClient(transport=client_a._transport, base_url="http://testserver")
        async with anon:
            assert (await anon.get(f"/v1/apps/{app_a['id']}/namespaces")).status_code == 401

        # Create namespace (auto-slug, ignoring client-supplied application_id)
        create_resp = await client_a.post(
            f"/v1/apps/{app_a['id']}/namespaces",
            headers={settings.CSRF_HEADER_NAME: csrf_a},
            json={
                "name": "Customer Support",
                "description": "Support conversations",
                "application_id": app_b["id"],
            },
        )
        assert create_resp.status_code == 201, create_resp.text
        ns_a = create_resp.json()
        assert ns_a["application_id"] == app_a["id"]
        assert ns_a["slug"] == "customer-support"
        assert ns_a["description"] == "Support conversations"

        # Duplicate slug in same app rejected (409)
        dup_resp = await client_a.post(
            f"/v1/apps/{app_a['id']}/namespaces",
            headers={settings.CSRF_HEADER_NAME: csrf_a},
            json={"name": "Support v2", "slug": "customer-support"},
        )
        assert dup_resp.status_code == 409

        # Same slug allowed in User B's app
        ns_b_resp = await client_b.post(
            f"/v1/apps/{app_b['id']}/namespaces",
            headers={settings.CSRF_HEADER_NAME: csrf_b},
            json={"name": "Customer Support", "slug": "customer-support"},
        )
        assert ns_b_resp.status_code == 201

        # List & get owned namespace
        list_resp = await client_a.get(f"/v1/apps/{app_a['id']}/namespaces")
        assert list_resp.status_code == 200
        assert [item["id"] for item in list_resp.json()["items"]] == [ns_a["id"]]

        get_resp = await client_a.get(f"/v1/namespaces/{ns_a['id']}")
        assert get_resp.status_code == 200
        assert get_resp.json()["id"] == ns_a["id"]

        # Update name, slug, and clear description
        patch_resp = await client_a.patch(
            f"/v1/namespaces/{ns_a['id']}",
            headers={settings.CSRF_HEADER_NAME: csrf_a},
            json={"name": "Support Core", "slug": "support-core", "description": "   "},
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["name"] == "Support Core"
        assert patch_resp.json()["slug"] == "support-core"
        assert patch_resp.json()["description"] is None

        # User B cannot access, mutate, list, or create inside User A's app/namespace (uniform 404)
        assert (await client_b.get(f"/v1/apps/{app_a['id']}/namespaces")).status_code == 404
        assert (
            await client_b.post(
                f"/v1/apps/{app_a['id']}/namespaces",
                headers={settings.CSRF_HEADER_NAME: csrf_b},
                json={"name": "Hijack"},
            )
        ).status_code == 404
        assert (await client_b.get(f"/v1/namespaces/{ns_a['id']}")).status_code == 404
        assert (
            await client_b.patch(
                f"/v1/namespaces/{ns_a['id']}",
                headers={settings.CSRF_HEADER_NAME: csrf_b},
                json={"name": "Hijack"},
            )
        ).status_code == 404
        assert (
            await client_b.delete(
                f"/v1/namespaces/{ns_a['id']}",
                headers={settings.CSRF_HEADER_NAME: csrf_b},
            )
        ).status_code == 404

        # Delete owned namespace
        del_resp = await client_a.delete(
            f"/v1/namespaces/{ns_a['id']}",
            headers={settings.CSRF_HEADER_NAME: csrf_a},
        )
        assert del_resp.status_code == 204
        assert (await client_a.get(f"/v1/namespaces/{ns_a['id']}")).status_code == 404
        db_session.expire_all()
        assert await db_session.get(Namespace, uuid.UUID(ns_a["id"])) is None


async def test_agent_crud_permissions_and_cross_app_rejection(
    batch3_env: tuple[httpx.AsyncClient, AsyncSession, Settings],
) -> None:
    client_a, db_session, settings = batch3_env
    csrf_a, app_a1 = await _register_user_and_app(
        client_a, settings, email="perm-a@example.com", app_name="App One"
    )
    app_a2_resp = await client_a.post(
        "/v1/apps",
        headers={settings.CSRF_HEADER_NAME: csrf_a},
        json={"name": "App Two"},
    )
    assert app_a2_resp.status_code == 201
    app_a2 = app_a2_resp.json()

    # Create namespaces in App One and App Two
    ns_1 = (
        await client_a.post(
            f"/v1/apps/{app_a1['id']}/namespaces",
            headers={settings.CSRF_HEADER_NAME: csrf_a},
            json={"name": "Docs", "slug": "docs"},
        )
    ).json()
    ns_2 = (
        await client_a.post(
            f"/v1/apps/{app_a2['id']}/namespaces",
            headers={settings.CSRF_HEADER_NAME: csrf_a},
            json={"name": "Billing", "slug": "billing"},
        )
    ).json()

    # Create Agent in App One (ignoring client-supplied application_id)
    agent_resp = await client_a.post(
        f"/v1/apps/{app_a1['id']}/agents",
        headers={settings.CSRF_HEADER_NAME: csrf_a},
        json={
            "name": "support-bot",
            "description": "Reads docs",
            "application_id": app_a2["id"],
        },
    )
    assert agent_resp.status_code == 201
    agent_1 = agent_resp.json()
    assert agent_1["application_id"] == app_a1["id"]
    assert agent_1["is_active"] is True

    # Duplicate agent name in same application rejected (409)
    dup_agent = await client_a.post(
        f"/v1/apps/{app_a1['id']}/agents",
        headers={settings.CSRF_HEADER_NAME: csrf_a},
        json={"name": "support-bot"},
    )
    assert dup_agent.status_code == 409

    # Same agent name allowed in App Two
    agent_2 = (
        await client_a.post(
            f"/v1/apps/{app_a2['id']}/agents",
            headers={settings.CSRF_HEADER_NAME: csrf_a},
            json={"name": "support-bot"},
        )
    ).json()
    assert agent_2["application_id"] == app_a2["id"]

    # Agent starts with zero namespace permissions (no automatic access)
    initial_perms = await client_a.get(f"/v1/agents/{agent_1['id']}/namespaces")
    assert initial_perms.status_code == 200
    assert initial_perms.json() == {"items": [], "total": 0}

    agent_orm = await db_session.get(Agent, uuid.UUID(agent_1["id"]))
    ns1_orm = await db_session.get(Namespace, uuid.UUID(ns_1["id"]))
    ns2_orm = await db_session.get(Namespace, uuid.UUID(ns_2["id"]))
    assert agent_orm is not None and ns1_orm is not None and ns2_orm is not None

    for op in ("read", "write", "delete"):
        with pytest.raises(NamespaceAccessDeniedError):
            await authorize_namespace_access(
                db_session, agent=agent_orm, namespace=ns1_orm, operation=op
            )

    # Cross-application permission assignment rejected even for same human owner
    cross_put = await client_a.put(
        f"/v1/agents/{agent_1['id']}/namespaces/{ns_2['id']}/permissions",
        headers={settings.CSRF_HEADER_NAME: csrf_a},
        json={"can_read": True},
    )
    assert cross_put.status_code == 400

    # Cross-user permission assignment rejected with 404
    async with httpx.AsyncClient(
        transport=client_a._transport, base_url="http://testserver"
    ) as client_b:
        csrf_b, _ = await _register_user_and_app(client_b, settings, email="perm-b@example.com")
        assert (
            await client_b.put(
                f"/v1/agents/{agent_1['id']}/namespaces/{ns_1['id']}/permissions",
                headers={settings.CSRF_HEADER_NAME: csrf_b},
                json={"can_read": True},
            )
        ).status_code == 404
        assert (await client_b.get(f"/v1/agents/{agent_1['id']}")).status_code == 404
        assert (
            await client_b.delete(
                f"/v1/agents/{agent_1['id']}",
                headers={settings.CSRF_HEADER_NAME: csrf_b},
            )
        ).status_code == 404

    # Default restrictive permission when flags omitted: all False
    default_put = await client_a.put(
        f"/v1/agents/{agent_1['id']}/namespaces/{ns_1['id']}/permissions",
        headers={settings.CSRF_HEADER_NAME: csrf_a},
        json={},
    )
    assert default_put.status_code == 200
    assert default_put.json()["can_read"] is False
    assert default_put.json()["can_write"] is False
    assert default_put.json()["can_delete"] is False

    # Grant read-only -> authorizes read, rejects write and delete
    await client_a.put(
        f"/v1/agents/{agent_1['id']}/namespaces/{ns_1['id']}/permissions",
        headers={settings.CSRF_HEADER_NAME: csrf_a},
        json={"can_read": True},
    )
    perm_read = await authorize_namespace_access(
        db_session, agent=agent_orm, namespace=ns1_orm, operation="read"
    )
    assert perm_read.can_read is True
    with pytest.raises(NamespaceAccessDeniedError):
        await authorize_namespace_access(
            db_session, agent=agent_orm, namespace=ns1_orm, operation="write"
        )
    with pytest.raises(NamespaceAccessDeniedError):
        await authorize_namespace_access(
            db_session, agent=agent_orm, namespace=ns1_orm, operation="delete"
        )

    # Grant write-only (omitting can_read must NOT retain old can_read=True)
    write_put = await client_a.put(
        f"/v1/agents/{agent_1['id']}/namespaces/{ns_1['id']}/permissions",
        headers={settings.CSRF_HEADER_NAME: csrf_a},
        json={"can_write": True},
    )
    assert write_put.status_code == 200
    assert write_put.json()["can_read"] is False
    assert write_put.json()["can_write"] is True
    assert write_put.json()["can_delete"] is False
    await authorize_namespace_access(
        db_session, agent=agent_orm, namespace=ns1_orm, operation="write"
    )
    with pytest.raises(NamespaceAccessDeniedError):
        await authorize_namespace_access(
            db_session, agent=agent_orm, namespace=ns1_orm, operation="read"
        )

    # Grant delete-only -> permits delete only
    await client_a.put(
        f"/v1/agents/{agent_1['id']}/namespaces/{ns_1['id']}/permissions",
        headers={settings.CSRF_HEADER_NAME: csrf_a},
        json={"can_delete": True},
    )
    await authorize_namespace_access(
        db_session, agent=agent_orm, namespace=ns1_orm, operation="delete"
    )
    with pytest.raises(NamespaceAccessDeniedError):
        await authorize_namespace_access(
            db_session, agent=agent_orm, namespace=ns1_orm, operation="write"
        )

    # Cross-application authorize_namespace_access always denied
    with pytest.raises(NamespaceAccessDeniedError):
        await authorize_namespace_access(
            db_session, agent=agent_orm, namespace=ns2_orm, operation="read"
        )

    # Inactive agent denied even with explicit permission
    await client_a.patch(
        f"/v1/agents/{agent_1['id']}",
        headers={settings.CSRF_HEADER_NAME: csrf_a},
        json={"is_active": False},
    )
    await db_session.refresh(agent_orm)
    assert agent_orm.is_active is False
    with pytest.raises(NamespaceAccessDeniedError):
        await authorize_namespace_access(
            db_session, agent=agent_orm, namespace=ns1_orm, operation="delete"
        )

    agent_1_id = uuid.UUID(agent_1["id"])
    # Revoking permission removes row immediately
    del_perm = await client_a.delete(
        f"/v1/agents/{agent_1['id']}/namespaces/{ns_1['id']}/permissions",
        headers={settings.CSRF_HEADER_NAME: csrf_a},
    )
    assert del_perm.status_code == 204
    db_session.expire_all()
    perms_rows = (
        await db_session.scalars(
            select(AgentNamespacePermission).where(AgentNamespacePermission.agent_id == agent_1_id)
        )
    ).all()
    assert perms_rows == []

    # Delete agent cleans up cleanly
    assert (
        await client_a.delete(
            f"/v1/agents/{agent_1['id']}",
            headers={settings.CSRF_HEADER_NAME: csrf_a},
        )
    ).status_code == 204
    db_session.expire_all()
    assert await db_session.get(Agent, agent_1_id) is None


async def test_api_key_lifecycle_machine_auth_and_usage_logging(
    batch3_env: tuple[httpx.AsyncClient, AsyncSession, Settings],
    caplog: pytest.LogCaptureFixture,
) -> None:
    client_a, db_session, settings = batch3_env
    caplog.set_level(logging.DEBUG)

    csrf_a, app_a = await _register_user_and_app(client_a, settings, email="keys-a@example.com")
    ns_a = (
        await client_a.post(
            f"/v1/apps/{app_a['id']}/namespaces",
            headers={settings.CSRF_HEADER_NAME: csrf_a},
            json={"name": "Memory Vault", "slug": "memory-vault"},
        )
    ).json()
    agent_a = (
        await client_a.post(
            f"/v1/apps/{app_a['id']}/agents",
            headers={settings.CSRF_HEADER_NAME: csrf_a},
            json={"name": "ingest-agent"},
        )
    ).json()
    await client_a.put(
        f"/v1/agents/{agent_a['id']}/namespaces/{ns_a['id']}/permissions",
        headers={settings.CSRF_HEADER_NAME: csrf_a},
        json={"can_read": True, "can_write": True},
    )

    # Issue API key; raw secret returned only once
    future_expiry = (datetime.now(UTC) + timedelta(days=7)).isoformat()
    key_resp = await client_a.post(
        f"/v1/agents/{agent_a['id']}/keys",
        headers={settings.CSRF_HEADER_NAME: csrf_a},
        json={"name": "prod-worker-key", "expires_at": future_expiry},
    )
    assert key_resp.status_code == 201, key_resp.text
    created_key = key_resp.json()
    raw_api_key = created_key["api_key"]
    key_id = created_key["id"]
    assert raw_api_key.startswith("cv_live_")
    assert created_key["key_prefix"] in raw_api_key
    assert "key_hash" not in created_key

    # Past expires_at rejected during creation
    past_key_resp = await client_a.post(
        f"/v1/agents/{agent_a['id']}/keys",
        headers={settings.CSRF_HEADER_NAME: csrf_a},
        json={
            "name": "bad-expiry",
            "expires_at": (datetime.now(UTC) - timedelta(minutes=1)).isoformat(),
        },
    )
    assert past_key_resp.status_code == 422

    # List and detail never return raw key or hash
    list_keys = await client_a.get(f"/v1/agents/{agent_a['id']}/keys")
    assert list_keys.status_code == 200
    assert list_keys.json()["total"] == 1
    assert "api_key" not in list_keys.json()["items"][0]
    assert "key_hash" not in list_keys.json()["items"][0]

    detail_key = await client_a.get(f"/v1/keys/{key_id}")
    assert detail_key.status_code == 200
    assert "api_key" not in detail_key.json()
    assert "key_hash" not in detail_key.json()

    # Verify DB stores only HMAC-SHA256 digest
    key_row = await db_session.get(ApiKey, uuid.UUID(key_id))
    assert key_row is not None
    assert key_row.key_hash != raw_api_key
    assert key_row.key_hash == hmac_hash_api_key(
        raw_api_key, pepper=settings.effective_api_key_pepper
    )
    assert key_row.last_used_at is None

    # Tenant isolation: User B cannot view, list, issue, or revoke User A's keys
    async with httpx.AsyncClient(
        transport=client_a._transport, base_url="http://testserver"
    ) as client_b:
        csrf_b, _ = await _register_user_and_app(client_b, settings, email="keys-b@example.com")
        assert (await client_b.get(f"/v1/agents/{agent_a['id']}/keys")).status_code == 404
        assert (await client_b.get(f"/v1/keys/{key_id}")).status_code == 404
        assert (
            await client_b.delete(
                f"/v1/keys/{key_id}",
                headers={settings.CSRF_HEADER_NAME: csrf_b},
            )
        ).status_code == 404

    # Separation of auth mechanisms:
    # 1) Human session cookie cannot authenticate GET /v1/agents/me
    assert (await client_a.get("/v1/agents/me")).status_code == 401
    # 2) Machine Bearer key cannot authenticate human control-plane endpoints
    async with httpx.AsyncClient(
        transport=client_a._transport, base_url="http://testserver"
    ) as machine_client:
        assert (
            await machine_client.get(
                "/v1/apps",
                headers={"Authorization": f"Bearer {raw_api_key}"},
            )
        ).status_code == 401

        # Valid machine authentication succeeds with rate-limit headers
        me_resp = await machine_client.get(
            "/v1/agents/me",
            headers={"Authorization": f"Bearer {raw_api_key}"},
        )
        assert me_resp.status_code == 200, me_resp.text
        me_data = me_resp.json()
        assert me_data["agent_id"] == agent_a["id"]
        assert me_data["application_id"] == app_a["id"]
        assert me_data["agent_name"] == "ingest-agent"
        assert me_data["api_key_id"] == key_id
        assert len(me_data["permissions"]) == 1
        assert me_data["permissions"][0]["namespace_slug"] == "memory-vault"
        assert me_data["permissions"][0]["can_read"] is True
        assert me_data["permissions"][0]["can_write"] is True
        assert me_data["permissions"][0]["can_delete"] is False
        assert me_resp.headers["X-RateLimit-Limit"] == "20"
        assert me_resp.headers["X-RateLimit-Remaining"] == "19"
        assert "X-RateLimit-Reset" in me_resp.headers

        # last_used_at was populated and throttled on immediate second request
        await db_session.refresh(key_row)
        first_used = key_row.last_used_at
        assert first_used is not None
        me_resp_2 = await machine_client.get(
            "/v1/agents/me",
            headers={"Authorization": f"Bearer {raw_api_key}"},
        )
        assert me_resp_2.status_code == 200
        await db_session.refresh(key_row)
        assert key_row.last_used_at == first_used

        # Usage logs recorded accurately and without raw key
        usage_rows = (
            await db_session.scalars(
                select(ApiUsageLog)
                .where(ApiUsageLog.api_key_id == key_row.id)
                .order_by(ApiUsageLog.created_at.asc())
            )
        ).all()
        assert len(usage_rows) == 2
        assert usage_rows[0].application_id == uuid.UUID(app_a["id"])
        assert usage_rows[0].agent_id == uuid.UUID(agent_a["id"])
        assert usage_rows[0].method == "GET"
        assert usage_rows[0].path == "/v1/agents/me"
        assert usage_rows[0].status_code == 200
        assert usage_rows[0].latency_ms >= 0

        # Malformed, wrong-secret, inactive-agent, expired, and revoked keys return uniform 401
        bad_format = await machine_client.get(
            "/v1/agents/me",
            headers={"Authorization": "Bearer not-a-valid-key"},
        )
        unknown_prefix = await machine_client.get(
            "/v1/agents/me",
            headers={"Authorization": f"Bearer cv_live_00000000_{'A' * 43}"},
        )
        wrong_secret = await machine_client.get(
            "/v1/agents/me",
            headers={"Authorization": f"Bearer {created_key['key_prefix']}_{'B' * 43}"},
        )
        assert bad_format.status_code == 401
        assert unknown_prefix.status_code == 401
        assert wrong_secret.status_code == 401
        assert bad_format.json() == unknown_prefix.json() == wrong_secret.json()

        # Inactive agent returns identical 401
        await client_a.patch(
            f"/v1/agents/{agent_a['id']}",
            headers={settings.CSRF_HEADER_NAME: csrf_a},
            json={"is_active": False},
        )
        inactive_resp = await machine_client.get(
            "/v1/agents/me",
            headers={"Authorization": f"Bearer {raw_api_key}"},
        )
        assert inactive_resp.status_code == 401
        assert inactive_resp.json() == bad_format.json()

        # Re-activate agent, then expire key -> identical 401
        await client_a.patch(
            f"/v1/agents/{agent_a['id']}",
            headers={settings.CSRF_HEADER_NAME: csrf_a},
            json={"is_active": True},
        )
        key_row.expires_at = datetime.now(UTC) - timedelta(seconds=5)
        await db_session.commit()
        expired_resp = await machine_client.get(
            "/v1/agents/me",
            headers={"Authorization": f"Bearer {raw_api_key}"},
        )
        assert expired_resp.status_code == 401
        assert expired_resp.json() == bad_format.json()

        # Restore expiry, then revoke key -> takes effect immediately with identical 401
        key_row.expires_at = datetime.now(UTC) + timedelta(days=1)
        await db_session.commit()
        assert (
            await machine_client.get(
                "/v1/agents/me",
                headers={"Authorization": f"Bearer {raw_api_key}"},
            )
        ).status_code == 200

        revoke_resp = await client_a.delete(
            f"/v1/keys/{key_id}",
            headers={settings.CSRF_HEADER_NAME: csrf_a},
        )
        assert revoke_resp.status_code == 200
        assert revoke_resp.json()["revoked_at"] is not None

        revoked_auth_resp = await machine_client.get(
            "/v1/agents/me",
            headers={"Authorization": f"Bearer {raw_api_key}"},
        )
        assert revoked_auth_resp.status_code == 401
        assert revoked_auth_resp.json() == bad_format.json()

    # Raw API key never appears in application logs
    assert raw_api_key not in caplog.text


async def test_atomic_concurrent_rate_limiting_returns_429_and_logs_usage(
    test_db_url: str,
) -> None:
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
        API_KEY_PEPPER="test-pepper-at-least-32-characters-long",
        AGENT_RATE_LIMIT_ENABLED=True,
        AGENT_RATE_LIMIT_REQUESTS_PER_MINUTE=5,
    )
    application = create_app(settings)
    db_engine = create_db_engine(test_db_url)
    session_factory = create_session_factory(db_engine)

    async with application.router.lifespan_context(application):
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            csrf, app_data = await _register_user_and_app(
                client, settings, email="ratelimit@example.com"
            )
            agent_data = (
                await client.post(
                    f"/v1/apps/{app_data['id']}/agents",
                    headers={settings.CSRF_HEADER_NAME: csrf},
                    json={"name": "burst-agent"},
                )
            ).json()
            key_data = (
                await client.post(
                    f"/v1/agents/{agent_data['id']}/keys",
                    headers={settings.CSRF_HEADER_NAME: csrf},
                    json={"name": "burst-key"},
                )
            ).json()
            raw_key = key_data["api_key"]

            # Fire 10 concurrent requests against a 5 req/min limit
            async def hit_me() -> httpx.Response:
                return await client.get(
                    "/v1/agents/me",
                    headers={"Authorization": f"Bearer {raw_key}"},
                )

            responses = await asyncio.gather(*(hit_me() for _ in range(10)))
            statuses = sorted(resp.status_code for resp in responses)
            assert statuses == [200] * 5 + [429] * 5

            limited = [resp for resp in responses if resp.status_code == 429]
            for resp in limited:
                assert resp.headers["X-RateLimit-Limit"] == "5"
                assert resp.headers["X-RateLimit-Remaining"] == "0"
                assert "X-RateLimit-Reset" in resp.headers
                assert int(resp.headers["Retry-After"]) >= 1

            async with session_factory() as db_session:
                window_row = await db_session.scalar(
                    select(AgentRateLimitWindow).where(
                        AgentRateLimitWindow.agent_id == uuid.UUID(agent_data["id"])
                    )
                )
                assert window_row is not None
                assert window_row.request_count == 6  # Capped at limit + 1

                log_rows = (
                    await db_session.scalars(
                        select(ApiUsageLog).where(
                            ApiUsageLog.agent_id == uuid.UUID(agent_data["id"])
                        )
                    )
                ).all()
                assert len(log_rows) == 10
                assert sorted(row.status_code for row in log_rows) == [200] * 5 + [429] * 5

    await db_engine.dispose()
