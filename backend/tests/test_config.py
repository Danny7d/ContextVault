import pytest
from pydantic import ValidationError

from app.core.config import Settings, get_settings
from app.main import create_app


def test_missing_database_url_raises_validation_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "   ",
        "sqlite:///./dev.db",
        "mysql://user:pass@localhost:3306/db",
        "postgresql+psycopg://localhost",
        "postgresql+psycopg://localhost/",
    ],
)
def test_invalid_database_url_rejected(monkeypatch: pytest.MonkeyPatch, bad_url: str) -> None:
    monkeypatch.setenv("DATABASE_URL", bad_url)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


@pytest.mark.parametrize(
    ("raw_url", "expected_url"),
    [
        (
            "postgres://user:pass@db.example.com:5432/contextvault",
            "postgresql+psycopg://user:pass@db.example.com:5432/contextvault",
        ),
        (
            "postgresql://user:pass@localhost:5432/contextvault",
            "postgresql+psycopg://user:pass@localhost:5432/contextvault",
        ),
        (
            "postgresql+psycopg://user:pass@localhost:5432/contextvault",
            "postgresql+psycopg://user:pass@localhost:5432/contextvault",
        ),
    ],
)
def test_database_url_normalized_to_psycopg(
    monkeypatch: pytest.MonkeyPatch, raw_url: str, expected_url: str
) -> None:
    monkeypatch.setenv("DATABASE_URL", raw_url)
    settings = Settings(_env_file=None)
    assert settings.DATABASE_URL == expected_url


def test_mvp_embedding_defaults_and_secret_masking(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/cv")
    monkeypatch.setenv("EMBEDDING_API_KEY", "sk-super-secret-value")
    monkeypatch.setenv("SECRET_KEY", "dev-secret-key")

    settings = Settings(_env_file=None)

    assert settings.EMBEDDING_PROVIDER == "openai"
    assert settings.EMBEDDING_MODEL == "text-embedding-3-small"
    assert settings.EMBEDDING_MODEL_VERSION == "1"
    assert settings.EMBEDDING_DIMENSIONS == 1536
    assert settings.EMBEDDING_CONNECT_TIMEOUT_SECONDS == 5.0
    assert settings.EMBEDDING_READ_TIMEOUT_SECONDS == 15.0
    assert "sk-super-secret-value" not in repr(settings)
    assert "dev-secret-key" not in repr(settings)


def test_embedding_dimensions_over_hnsw_limit_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/cv")
    monkeypatch.setenv("EMBEDDING_DIMENSIONS", "3072")

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_cors_origins_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/cv")
    monkeypatch.setenv("CORS_ORIGINS", "http://localhost:3000, https://cv.vercel.app ")
    assert Settings(_env_file=None).CORS_ORIGINS == [
        "http://localhost:3000",
        "https://cv.vercel.app",
    ]

    monkeypatch.setenv("CORS_ORIGINS", '["https://a.example.com", "https://b.example.com"]')
    assert Settings(_env_file=None).CORS_ORIGINS == [
        "https://a.example.com",
        "https://b.example.com",
    ]

    monkeypatch.setenv("CORS_ORIGINS", "")
    assert Settings(_env_file=None).CORS_ORIGINS == []


def test_production_rejects_debug_wildcard_cors_and_weak_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    strong_secret = "a" * 32
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/cv")
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("CORS_ORIGINS", "https://app.contextvault.dev")
    monkeypatch.setenv("SECRET_KEY", strong_secret)
    monkeypatch.setenv("JWT_SECRET_KEY", strong_secret)
    monkeypatch.setenv("API_KEY_PEPPER", strong_secret)

    # Valid production config succeeds
    prod_settings = Settings(_env_file=None)
    assert prod_settings.ENVIRONMENT == "production"

    # DEBUG=true rejected
    monkeypatch.setenv("DEBUG", "true")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)
    monkeypatch.setenv("DEBUG", "false")

    # Wildcard CORS rejected
    monkeypatch.setenv("CORS_ORIGINS", "*")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)
    monkeypatch.setenv("CORS_ORIGINS", "https://app.contextvault.dev")

    # Placeholder secret rejected
    monkeypatch.setenv("JWT_SECRET_KEY", "replace-with-a-secure-jwt-secret-key")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)
    monkeypatch.setenv("JWT_SECRET_KEY", strong_secret)

    # Disabling secure cookies in production rejected
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "false")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)
    monkeypatch.delenv("SESSION_COOKIE_SECURE")

    # Missing API_KEY_PEPPER in production rejected
    monkeypatch.delenv("API_KEY_PEPPER")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_api_key_pepper_fallback_only_in_dev_and_test(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/cv")
    monkeypatch.delenv("API_KEY_PEPPER", raising=False)

    monkeypatch.setenv("ENVIRONMENT", "development")
    assert Settings(_env_file=None).effective_api_key_pepper

    monkeypatch.setenv("ENVIRONMENT", "staging")
    with pytest.raises(ValueError, match="API_KEY_PEPPER"):
        _ = Settings(_env_file=None).effective_api_key_pepper


def test_session_cookie_security_defaults_and_samesite_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/cv")
    monkeypatch.setenv("ENVIRONMENT", "development")
    dev_settings = Settings(_env_file=None)
    assert dev_settings.effective_cookie_secure is False
    assert dev_settings.SESSION_COOKIE_SAMESITE == "lax"

    # SameSite=None without Secure cookies rejected
    monkeypatch.setenv("SESSION_COOKIE_SAMESITE", "none")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)

    # SameSite=None with Secure=True succeeds
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "true")
    cross_site_settings = Settings(_env_file=None)
    assert cross_site_settings.effective_cookie_secure is True
    assert cross_site_settings.SESSION_COOKIE_SAMESITE == "none"


def test_get_settings_cache_and_create_app(monkeypatch: pytest.MonkeyPatch) -> None:
    get_settings.cache_clear()
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/cv")
    monkeypatch.setenv("APP_NAME", "Custom Vault API")

    first = get_settings()
    second = get_settings()
    assert first is second

    custom_app = create_app(first)
    assert custom_app.title == "Custom Vault API"
    assert custom_app.state.settings is first

    get_settings.cache_clear()
