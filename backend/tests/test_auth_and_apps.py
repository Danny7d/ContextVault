import logging
import secrets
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
from app.core.security import hash_token
from app.main import create_app
from app.models import Application, Namespace, User, UserSession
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
async def test_app_env(
    test_db_url: str,
) -> AsyncIterator[tuple[httpx.AsyncClient, AsyncSession, Settings]]:
    """Provide an isolated FastAPI client and direct DB session against `*_test`."""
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


async def _register_client(
    client: httpx.AsyncClient,
    *,
    email: str,
    password: str = "StrongPass123!",
) -> tuple[dict, str]:
    resp = await client.post(
        "/v1/auth/register",
        json={"email": email, "password": password},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    return body, body["csrf_token"]


async def test_register_login_me_logout_and_token_security(
    test_app_env: tuple[httpx.AsyncClient, AsyncSession, Settings],
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, db_session, settings = test_app_env
    caplog.set_level(logging.DEBUG)

    raw_password = "MySuperSecretPassword123!"
    reg_resp = await client.post(
        "/v1/auth/register",
        json={"email": "  Alice@Example.COM ", "password": raw_password},
    )
    assert reg_resp.status_code == 201
    reg_data = reg_resp.json()
    assert reg_data["user"]["email"] == "alice@example.com"
    assert reg_data["user"]["is_active"] is True
    assert "password" not in reg_data["user"]
    assert "password_hash" not in reg_data["user"]

    # Verify cookies set & attributes
    set_cookie_headers = reg_resp.headers.get_list("set-cookie")
    session_cookie_header = next(
        h for h in set_cookie_headers if h.startswith(f"{settings.SESSION_COOKIE_NAME}=")
    )
    csrf_cookie_header = next(
        h for h in set_cookie_headers if h.startswith(f"{settings.CSRF_COOKIE_NAME}=")
    )
    assert "HttpOnly" in session_cookie_header
    assert "SameSite=lax" in session_cookie_header
    assert "Path=/" in session_cookie_header
    assert "HttpOnly" not in csrf_cookie_header
    assert "SameSite=lax" in csrf_cookie_header

    raw_session_token = client.cookies.get(settings.SESSION_COOKIE_NAME)
    raw_csrf_token = reg_data["csrf_token"]
    assert raw_session_token is not None
    assert raw_csrf_token == client.cookies.get(settings.CSRF_COOKIE_NAME)

    # Verify password hashed with Argon2id and session token stored only as SHA-256 hash
    user_row = await db_session.scalar(select(User).where(User.email == "alice@example.com"))
    assert user_row is not None
    assert user_row.password_hash != raw_password
    assert user_row.password_hash.startswith("$argon2id$")

    session_row = await db_session.scalar(
        select(UserSession).where(UserSession.user_id == user_row.id)
    )
    assert session_row is not None
    assert session_row.token_hash != raw_session_token
    assert session_row.token_hash == hash_token(raw_session_token)
    assert session_row.csrf_token_hash != raw_csrf_token
    assert session_row.csrf_token_hash == hash_token(raw_csrf_token)
    assert session_row.last_used_at is None
    assert session_row.revoked_at is None

    # Duplicate registration (case/whitespace variation) rejected
    dup_resp = await client.post(
        "/v1/auth/register",
        json={"email": "alice@example.com", "password": raw_password},
    )
    assert dup_resp.status_code == 409

    # Authenticated /me succeeds and updates last_used_at
    me_resp = await client.get("/v1/auth/me")
    assert me_resp.status_code == 200
    assert me_resp.json()["user"]["email"] == "alice@example.com"
    await db_session.refresh(session_row)
    assert session_row.last_used_at is not None

    # Logout requires CSRF; valid logout revokes session and clears cookies
    bad_logout = await client.post("/v1/auth/logout")
    assert bad_logout.status_code == 403

    logout_resp = await client.post(
        "/v1/auth/logout",
        headers={settings.CSRF_HEADER_NAME: raw_csrf_token},
    )
    assert logout_resp.status_code == 200
    await db_session.refresh(session_row)
    assert session_row.revoked_at is not None

    # Subsequent /me without cookies fails, and replaying revoked token fails
    assert (await client.get("/v1/auth/me")).status_code == 401
    replay_resp = await client.get(
        "/v1/auth/me",
        headers={"Cookie": f"{settings.SESSION_COOKIE_NAME}={raw_session_token}"},
    )
    assert replay_resp.status_code == 401

    # Login with valid normalized email issues a new active session
    login_resp = await client.post(
        "/v1/auth/login",
        json={"email": "ALICE@EXAMPLE.COM", "password": raw_password},
    )
    assert login_resp.status_code == 200
    new_session_token = client.cookies.get(settings.SESSION_COOKIE_NAME)
    new_csrf_token = login_resp.json()["csrf_token"]
    assert new_session_token is not None
    assert new_session_token != raw_session_token

    # Sensitive credentials/tokens must never appear in application logs
    assert raw_password not in caplog.text
    assert user_row.password_hash not in caplog.text
    assert raw_session_token not in caplog.text
    assert new_session_token not in caplog.text
    assert raw_csrf_token not in caplog.text
    assert new_csrf_token not in caplog.text


async def test_login_rejects_wrong_password_unknown_email_inactive_and_expired_sessions(
    test_app_env: tuple[httpx.AsyncClient, AsyncSession, Settings],
) -> None:
    client, db_session, settings = test_app_env
    await _register_client(client, email="bob@example.com", password="CorrectPassword1!")

    # Capture session token before clearing client cookies
    active_token = client.cookies.get(settings.SESSION_COOKIE_NAME)
    assert active_token is not None

    # Wrong password vs unknown email must return identical generic error
    wrong_pw = await client.post(
        "/v1/auth/login",
        json={"email": "bob@example.com", "password": "WrongPassword!"},
    )
    unknown_email = await client.post(
        "/v1/auth/login",
        json={"email": "nobody@example.com", "password": "WrongPassword!"},
    )
    assert wrong_pw.status_code == 401
    assert unknown_email.status_code == 401
    assert wrong_pw.json() == unknown_email.json() == {"detail": "Invalid email or password"}

    # Expired session is rejected
    session_row = await db_session.scalar(
        select(UserSession).where(UserSession.token_hash == hash_token(active_token))
    )
    assert session_row is not None
    session_row.expires_at = datetime.now(UTC) - timedelta(minutes=5)
    await db_session.commit()

    expired_resp = await client.get(
        "/v1/auth/me",
        headers={"Cookie": f"{settings.SESSION_COOKIE_NAME}={active_token}"},
    )
    assert expired_resp.status_code == 401

    # Restore expiry, then deactivate user -> /me rejects and login returns generic 401
    session_row.expires_at = datetime.now(UTC) + timedelta(hours=1)
    user_row = await db_session.scalar(select(User).where(User.email == "bob@example.com"))
    assert user_row is not None
    user_row.is_active = False
    await db_session.commit()

    inactive_me = await client.get(
        "/v1/auth/me",
        headers={"Cookie": f"{settings.SESSION_COOKIE_NAME}={active_token}"},
    )
    assert inactive_me.status_code == 403

    inactive_login = await client.post(
        "/v1/auth/login",
        json={"email": "bob@example.com", "password": "CorrectPassword1!"},
    )
    assert inactive_login.status_code == 401
    assert inactive_login.json() == {"detail": "Invalid email or password"}


async def test_application_ownership_crud_isolation_and_cascades(
    test_app_env: tuple[httpx.AsyncClient, AsyncSession, Settings],
) -> None:
    client_a, db_session, settings = test_app_env

    # Unauthenticated access rejected on all /v1/apps routes
    assert (await client_a.get("/v1/apps")).status_code == 401
    assert (await client_a.post("/v1/apps", json={"name": "Anon"})).status_code == 401
    fake_id = uuid.uuid4()
    assert (await client_a.get(f"/v1/apps/{fake_id}")).status_code == 401
    assert (await client_a.patch(f"/v1/apps/{fake_id}", json={"name": "X"})).status_code == 401
    assert (await client_a.delete(f"/v1/apps/{fake_id}")).status_code == 401

    # Register User A and User B on separate cookie jars
    transport = client_a._transport
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client_b:
        reg_a, csrf_a = await _register_client(client_a, email="owner-a@example.com")
        reg_b, csrf_b = await _register_client(client_b, email="owner-b@example.com")
        user_a_id = reg_a["user"]["id"]
        user_b_id = reg_b["user"]["id"]

        # Client-supplied user_id cannot override session ownership
        create_a = await client_a.post(
            "/v1/apps",
            headers={settings.CSRF_HEADER_NAME: csrf_a},
            json={
                "name": "Support Memory",
                "slug": "support-memory",
                "user_id": user_b_id,
            },
        )
        assert create_a.status_code == 201
        app_a = create_a.json()
        assert app_a["user_id"] == user_a_id
        assert app_a["slug"] == "support-memory"

        # Duplicate slug for the same user rejected
        dup_slug_a = await client_a.post(
            "/v1/apps",
            headers={settings.CSRF_HEADER_NAME: csrf_a},
            json={"name": "Duplicate", "slug": "support-memory"},
        )
        assert dup_slug_a.status_code == 409

        # Same slug allowed for User B (per-user uniqueness, not global)
        create_b = await client_b.post(
            "/v1/apps",
            headers={settings.CSRF_HEADER_NAME: csrf_b},
            json={"name": "User B Support", "slug": "support-memory"},
        )
        assert create_b.status_code == 201
        app_b = create_b.json()
        assert app_b["user_id"] == user_b_id

        # Listing returns only the authenticated user's applications
        list_a = await client_a.get("/v1/apps")
        assert list_a.status_code == 200
        assert [item["id"] for item in list_a.json()["items"]] == [app_a["id"]]

        list_b = await client_b.get("/v1/apps")
        assert list_b.status_code == 200
        assert [item["id"] for item in list_b.json()["items"]] == [app_b["id"]]

        # Owner can retrieve and update their own app
        get_a = await client_a.get(f"/v1/apps/{app_a['id']}")
        assert get_a.status_code == 200
        assert get_a.json()["name"] == "Support Memory"

        patch_a = await client_a.patch(
            f"/v1/apps/{app_a['id']}",
            headers={settings.CSRF_HEADER_NAME: csrf_a},
            json={"name": "Support Memory v2", "slug": "support-v2"},
        )
        assert patch_a.status_code == 200
        assert patch_a.json()["name"] == "Support Memory v2"
        assert patch_a.json()["slug"] == "support-v2"

        # User B gets consistent 404 (not 403) when accessing/mutating User A's app
        not_found_resp = await client_b.get(f"/v1/apps/{uuid.uuid4()}")
        other_get = await client_b.get(f"/v1/apps/{app_a['id']}")
        other_patch = await client_b.patch(
            f"/v1/apps/{app_a['id']}",
            headers={settings.CSRF_HEADER_NAME: csrf_b},
            json={"name": "Hijacked"},
        )
        other_delete = await client_b.delete(
            f"/v1/apps/{app_a['id']}",
            headers={settings.CSRF_HEADER_NAME: csrf_b},
        )
        assert not_found_resp.status_code == 404
        assert other_get.status_code == 404
        assert other_patch.status_code == 404
        assert other_delete.status_code == 404
        assert other_get.json() == not_found_resp.json()

        # Deleting owned app cascades child records (e.g., Namespace) cleanly
        ns = Namespace(
            application_id=uuid.UUID(app_a["id"]),
            name="Default",
            slug="default",
        )
        db_session.add(ns)
        await db_session.commit()
        ns_id = ns.id

        del_a = await client_a.delete(
            f"/v1/apps/{app_a['id']}",
            headers={settings.CSRF_HEADER_NAME: csrf_a},
        )
        assert del_a.status_code == 204
        assert await client_a.get(f"/v1/apps/{app_a['id']}") is not None
        assert (await client_a.get(f"/v1/apps/{app_a['id']}")).status_code == 404

        db_session.expire_all()
        assert await db_session.get(Application, uuid.UUID(app_a["id"])) is None
        assert await db_session.get(Namespace, ns_id) is None


async def test_csrf_and_origin_protection_enforced_and_production_cookie_flags(
    test_app_env: tuple[httpx.AsyncClient, AsyncSession, Settings],
    test_db_url: str,
) -> None:
    client, _, settings = test_app_env
    _, csrf_token = await _register_client(client, email="csrf@example.com")

    # Missing X-CSRF-Token rejected
    no_header = await client.post("/v1/apps", json={"name": "No Header"})
    assert no_header.status_code == 403

    # Mismatched X-CSRF-Token rejected
    bad_header = await client.post(
        "/v1/apps",
        headers={settings.CSRF_HEADER_NAME: "wrong-token"},
        json={"name": "Wrong Header"},
    )
    assert bad_header.status_code == 403

    # Untrusted Origin rejected even with valid CSRF token
    evil_origin = await client.post(
        "/v1/apps",
        headers={
            settings.CSRF_HEADER_NAME: csrf_token,
            "Origin": "https://evil.attacker.example",
        },
        json={"name": "Evil Origin"},
    )
    assert evil_origin.status_code == 403

    # Allowed CORS Origin with valid CSRF token succeeds
    good_origin = await client.post(
        "/v1/apps",
        headers={
            settings.CSRF_HEADER_NAME: csrf_token,
            "Origin": "http://localhost:3000",
        },
        json={"name": "Allowed Origin App"},
    )
    assert good_origin.status_code == 201
    app_id = good_origin.json()["id"]

    # Missing CSRF cookie rejected even if X-CSRF-Token header matches session
    session_cookie_val = client.cookies.get(settings.SESSION_COOKIE_NAME)
    assert session_cookie_val is not None
    async with httpx.AsyncClient(
        transport=client._transport,
        base_url="http://testserver",
        cookies={settings.SESSION_COOKIE_NAME: session_cookie_val},
    ) as bare_client:
        bare_resp = await bare_client.delete(
            f"/v1/apps/{app_id}",
            headers={settings.CSRF_HEADER_NAME: csrf_token},
        )
        assert bare_resp.status_code == 403

    # Production environment sets Secure flag on both cookies
    prod_settings = Settings(
        _env_file=None,
        DATABASE_URL=test_db_url,
        ENVIRONMENT="production",
        CORS_ORIGINS=["https://app.contextvault.dev"],
        REQUIRE_SUBJECT_TOKEN=True,
        SECRET_KEY=secrets.token_hex(32),
        JWT_SECRET_KEY=secrets.token_hex(32),
        API_KEY_PEPPER=secrets.token_hex(32),
        SESSION_COOKIE_SAMESITE="lax",
    )
    prod_app = create_app(prod_settings)
    async with prod_app.router.lifespan_context(prod_app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=prod_app),
            base_url="https://api.contextvault.dev",
        ) as prod_client:
            prod_resp = await prod_client.post(
                "/v1/auth/register",
                headers={"Origin": "https://app.contextvault.dev"},
                json={"email": "prod@example.com", "password": "ProdPassword123!"},
            )
            assert prod_resp.status_code == 201
            prod_cookies = prod_resp.headers.get_list("set-cookie")
            assert len(prod_cookies) == 2
            for cookie_header in prod_cookies:
                assert "Secure" in cookie_header
                assert "SameSite=lax" in cookie_header
