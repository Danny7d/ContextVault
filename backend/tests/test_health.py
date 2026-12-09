import httpx
import pytest

from app.core.config import Settings, get_settings
from app.main import create_app


async def test_health_check_reports_ok_with_real_database() -> None:
    application = create_app(get_settings())
    async with application.router.lifespan_context(application):
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            response = await client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


async def test_health_check_reports_unhealthy_when_database_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+psycopg://contextvault:invalid@127.0.0.1:59999/contextvault",
    )
    monkeypatch.setenv("ENVIRONMENT", "test")
    monkeypatch.setenv("DB_CONNECT_TIMEOUT_SECONDS", "1")
    monkeypatch.setenv("DB_HEALTH_TIMEOUT_SECONDS", "0.5")
    unavailable_settings = Settings(_env_file=None)

    application = create_app(unavailable_settings)
    async with application.router.lifespan_context(application):
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            response = await client.get("/health")

    assert response.status_code == 503
    assert response.json() == {"status": "unhealthy", "database": "unavailable"}
