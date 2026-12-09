import secrets

import pytest
from pydantic import ValidationError

from app.core.config import Settings, get_settings
from app.main import create_app


@pytest.fixture(autouse=True)
def _default_test_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """ENVIRONMENT is required; default it to test unless a test overrides it."""
    monkeypatch.setenv("ENVIRONMENT", "test")


def _prod_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Configure a fully valid production environment baseline."""
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/cv")
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("CORS_ORIGINS", "https://app.contextvault.dev")
    monkeypatch.setenv("REQUIRE_SUBJECT_TOKEN", "true")
    monkeypatch.setenv("SECRET_KEY", secrets.token_hex(32))
    monkeypatch.setenv("JWT_SECRET_KEY", secrets.token_hex(32))
    monkeypatch.setenv("API_KEY_PEPPER", secrets.token_hex(32))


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


def test_environment_must_be_configured_explicitly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An omitted ENVIRONMENT must fail startup rather than default to development."""
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/cv")
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_production_rejects_debug_wildcard_cors_and_weak_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _prod_env(monkeypatch)
    strong_secret = secrets.token_hex(32)
    monkeypatch.setenv("SECRET_KEY", strong_secret)
    jwt_secret = secrets.token_hex(32)
    monkeypatch.setenv("JWT_SECRET_KEY", jwt_secret)
    monkeypatch.setenv("API_KEY_PEPPER", secrets.token_hex(32))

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
    monkeypatch.setenv("JWT_SECRET_KEY", jwt_secret)

    # Disabling secure cookies in production rejected
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "false")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)
    monkeypatch.delenv("SESSION_COOKIE_SECURE")

    # Missing API_KEY_PEPPER in production rejected
    monkeypatch.delenv("API_KEY_PEPPER")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_production_jwt_secret_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Production must never boot with a missing, weak, or dev-fallback JWT secret."""
    _prod_env(monkeypatch)
    strong_secret = secrets.token_hex(32)
    monkeypatch.setenv("SECRET_KEY", strong_secret)
    monkeypatch.setenv("API_KEY_PEPPER", secrets.token_hex(32))

    # Missing JWT_SECRET_KEY prevents startup.
    monkeypatch.delenv("JWT_SECRET_KEY", raising=False)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)

    # Weak/short secret rejected.
    monkeypatch.setenv("JWT_SECRET_KEY", "too-short")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)

    # The literal development fallback value is rejected even though it is
    # long enough to pass the generic length check.
    monkeypatch.setenv("JWT_SECRET_KEY", "contextvault-dev-only-jwt-secret-key")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)

    # A strong unique secret is accepted.
    strong_jwt = secrets.token_hex(32)
    monkeypatch.setenv("JWT_SECRET_KEY", strong_jwt)
    prod = Settings(_env_file=None)
    assert prod.effective_jwt_secret == strong_jwt


def test_production_requires_subject_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Production must not start with unrestricted API-key-only memory access."""
    _prod_env(monkeypatch)
    assert Settings(_env_file=None).REQUIRE_SUBJECT_TOKEN is True

    monkeypatch.setenv("REQUIRE_SUBJECT_TOKEN", "false")
    with pytest.raises(ValidationError, match="REQUIRE_SUBJECT_TOKEN"):
        Settings(_env_file=None)

    monkeypatch.delenv("REQUIRE_SUBJECT_TOKEN")
    with pytest.raises(ValidationError, match="REQUIRE_SUBJECT_TOKEN"):
        Settings(_env_file=None)

    # Staging may still run legacy mode explicitly.
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.delenv("REQUIRE_SUBJECT_TOKEN", raising=False)
    assert Settings(_env_file=None).REQUIRE_SUBJECT_TOKEN is False


def test_production_rejects_dev_fallback_and_weak_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Known fallbacks, placeholders, and predictable secrets are rejected in production."""
    _prod_env(monkeypatch)

    weak_values = [
        "a" * 32,  # single repeated character
        "abcd" * 8,  # short repeating period
        "0123456789abcdef" * 4,  # sequential hex in the required encoding
        "my-super-secret-password-for-production",  # contains 'password'
        "The quick brown fox jumps over the lazy dog 1234567890",  # predictable passphrase
        "g" * 64,  # right length but wrong alphabet
        "A" * 64,  # non-canonical uppercase encoding
        f" {secrets.token_hex(32)} ",  # surrounding whitespace is not normalized
        "replace-with-a-secure-production-secret-value",  # placeholder prefix
        "contextvault-dev-only-api-key-pepper",  # dev fallback value
        "contextvault-dev-only-jwt-secret-key",  # dev fallback value
        "short-but-long-enough-looking",  # under 32 chars
    ]
    for field_name in ("SECRET_KEY", "JWT_SECRET_KEY", "API_KEY_PEPPER"):
        for weak in weak_values:
            monkeypatch.setenv(field_name, weak)
            with pytest.raises(ValidationError, match=field_name):
                Settings(_env_file=None)
        monkeypatch.setenv(field_name, secrets.token_hex(32))

    # Previous peppers follow the same generated-format policy during rotation.
    for previous in (
        "a" * 64,
        "0123456789abcdef" * 4,
        "The quick brown fox jumps over the lazy dog 1234567890",
        f" {secrets.token_hex(32)} ",
        "contextvault-dev-only-api-key-pepper",
    ):
        monkeypatch.setenv("API_KEY_PEPPER_PREVIOUS", previous)
        with pytest.raises(ValidationError, match="API_KEY_PEPPER_PREVIOUS"):
            Settings(_env_file=None)

    monkeypatch.setenv("API_KEY_PEPPER_PREVIOUS", secrets.token_hex(32))
    assert Settings(_env_file=None).API_KEY_PEPPER_PREVIOUS is not None


def test_production_secrets_require_canonical_csprng_encoding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Human phrases and arbitrary long strings cannot pass by length alone."""
    _prod_env(monkeypatch)
    for field_name in ("SECRET_KEY", "JWT_SECRET_KEY", "API_KEY_PEPPER"):
        for other_field in ("SECRET_KEY", "JWT_SECRET_KEY", "API_KEY_PEPPER"):
            monkeypatch.setenv(other_field, secrets.token_hex(32))
        monkeypatch.setenv(
            field_name,
            "The quick brown fox jumps over the lazy dog 1234567890",
        )
        with pytest.raises(ValidationError, match=field_name):
            Settings(_env_file=None)

    # The documented output shape from `openssl rand -hex 32` is accepted.
    generated_values = {
        field_name: secrets.token_hex(32)
        for field_name in ("SECRET_KEY", "JWT_SECRET_KEY", "API_KEY_PEPPER")
    }
    for field_name, value in generated_values.items():
        monkeypatch.setenv(field_name, value)
    monkeypatch.setenv("API_KEY_PEPPER_PREVIOUS", secrets.token_hex(32))
    assert Settings(_env_file=None).ENVIRONMENT == "production"

    # Reusing one setting's secret for another is rejected.
    monkeypatch.setenv("JWT_SECRET_KEY", generated_values["SECRET_KEY"])
    with pytest.raises(ValidationError, match="distinct"):
        Settings(_env_file=None)


def test_api_key_pepper_candidates_for_rotation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verification accepts current + previous pepper; issuance uses only current."""
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/cv")
    current = secrets.token_hex(32)
    previous = secrets.token_hex(32)
    monkeypatch.setenv("API_KEY_PEPPER", current)

    settings = Settings(_env_file=None)
    assert settings.api_key_pepper_candidates == (current,)
    assert settings.effective_api_key_pepper == current

    monkeypatch.setenv("API_KEY_PEPPER_PREVIOUS", previous)
    rotated = Settings(_env_file=None)
    assert rotated.api_key_pepper_candidates == (current, previous)
    # Issuance still uses only the current pepper.
    assert rotated.effective_api_key_pepper == current

    # A previous pepper identical to the current one is not duplicated.
    monkeypatch.setenv("API_KEY_PEPPER_PREVIOUS", current)
    assert Settings(_env_file=None).api_key_pepper_candidates == (current,)


def test_jwt_secret_fallback_only_in_dev_and_test(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/cv")
    monkeypatch.delenv("JWT_SECRET_KEY", raising=False)

    monkeypatch.setenv("ENVIRONMENT", "development")
    dev = Settings(_env_file=None)
    assert dev.effective_jwt_secret == "contextvault-dev-only-jwt-secret-key"

    monkeypatch.setenv("ENVIRONMENT", "test")
    assert Settings(_env_file=None).effective_jwt_secret

    # Staging/production raise on access rather than silently using the fallback.
    monkeypatch.setenv("ENVIRONMENT", "staging")
    with pytest.raises(ValueError, match="JWT_SECRET_KEY"):
        _ = Settings(_env_file=None).effective_jwt_secret


def test_require_subject_token_defaults_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/cv")
    assert Settings(_env_file=None).REQUIRE_SUBJECT_TOKEN is False
    monkeypatch.setenv("REQUIRE_SUBJECT_TOKEN", "true")
    assert Settings(_env_file=None).REQUIRE_SUBJECT_TOKEN is True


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
