import json
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlparse

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = BACKEND_DIR.parent

_PLACEHOLDER_PREFIXES = ("replace-with-", "change-me-", "your-")


class Settings(BaseSettings):
    """Application settings validated from environment variables and .env files."""

    model_config = SettingsConfigDict(
        env_file=(REPO_ROOT / ".env", BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    APP_NAME: str = "ContextVault API"
    ENVIRONMENT: Literal["development", "test", "staging", "production"] = "development"
    DEBUG: bool = False
    CORS_ORIGINS: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:3000"]
    )

    # Required PostgreSQL DSN (normalized to psycopg v3 driver)
    DATABASE_URL: str
    DB_POOL_SIZE: int = Field(default=5, ge=1, le=50)
    DB_MAX_OVERFLOW: int = Field(default=10, ge=0, le=100)
    DB_CONNECT_TIMEOUT_SECONDS: int = Field(default=5, ge=1, le=60)
    DB_HEALTH_TIMEOUT_SECONDS: float = Field(default=2.0, gt=0.0, le=30.0)

    # Security secrets (enforced as non-placeholder in production)
    SECRET_KEY: SecretStr | None = None
    JWT_SECRET_KEY: SecretStr | None = None
    API_KEY_PEPPER: SecretStr | None = None

    # Control-plane human sessions and CSRF protection
    SESSION_COOKIE_NAME: str = "cv_session"
    CSRF_COOKIE_NAME: str = "cv_csrf"
    CSRF_HEADER_NAME: str = "X-CSRF-Token"
    SESSION_TTL_HOURS: int = Field(default=168, ge=1, le=8760)
    SESSION_LAST_USED_TOUCH_SECONDS: int = Field(default=60, ge=0, le=86400)
    SESSION_COOKIE_DOMAIN: str | None = None
    SESSION_COOKIE_SECURE: bool | None = None
    SESSION_COOKIE_SAMESITE: Literal["lax", "strict", "none"] = "lax"

    # Machine API keys and atomic PostgreSQL rate limiting
    API_KEY_LAST_USED_TOUCH_SECONDS: int = Field(default=60, ge=0, le=86400)
    AGENT_RATE_LIMIT_ENABLED: bool = True
    AGENT_RATE_LIMIT_REQUESTS_PER_MINUTE: int = Field(default=60, ge=1, le=100000)

    # MVP embedding configuration (ADR-002 / ADR-003 / ADR-006)
    EMBEDDING_PROVIDER: str = "openai"
    EMBEDDING_MODEL: str = "text-embedding-3-small"
    EMBEDDING_MODEL_VERSION: str = "1"
    EMBEDDING_DIMENSIONS: int = Field(default=1536, ge=1, le=2000)
    EMBEDDING_BASE_URL: str = "https://api.openai.com/v1"
    EMBEDDING_CONNECT_TIMEOUT_SECONDS: float = Field(default=5.0, gt=0.0, le=60.0)
    EMBEDDING_READ_TIMEOUT_SECONDS: float = Field(default=15.0, gt=0.0, le=120.0)
    EMBEDDING_API_KEY: SecretStr | None = None

    # Memory lifecycle & idempotency (ADR-007)
    MEMORY_MAX_CONTENT_LENGTH: int = Field(default=32768, ge=1, le=1000000)
    IDEMPOTENCY_TTL_HOURS: int = Field(default=24, ge=1, le=720)

    # Hybrid retrieval & RRF ranking (ADR-014)
    HYBRID_SEARCH_VECTOR_CANDIDATES: int = Field(default=100, ge=1, le=500)
    HYBRID_SEARCH_LEXICAL_CANDIDATES: int = Field(default=100, ge=1, le=500)
    HYBRID_SEARCH_RRF_K: int = Field(default=60, ge=1, le=1000)
    HYBRID_SEARCH_HNSW_EF_SEARCH: int = Field(default=100, ge=1, le=1000)
    HYBRID_SEARCH_HNSW_ITERATIVE_SCAN: Literal["off", "relaxed_order", "strict_order"] = (
        "relaxed_order"
    )

    # Optional / deferred
    REDIS_URL: str | None = None

    @field_validator("DATABASE_URL")
    @classmethod
    def validate_database_url(cls, value: str) -> str:
        raw = value.strip()
        if not raw:
            raise ValueError("DATABASE_URL cannot be empty")

        parsed = urlparse(raw)
        if parsed.scheme in {"postgres", "postgresql"}:
            # SQLAlchemy defaults `postgresql://` to psycopg2; force installed psycopg3 driver.
            _, rest = raw.split("://", 1)
            raw = f"postgresql+psycopg://{rest}"
            parsed = urlparse(raw)
        elif parsed.scheme != "postgresql+psycopg":
            raise ValueError(
                "DATABASE_URL must use a PostgreSQL scheme (postgresql+psycopg:// or postgresql://)"
            )

        if not parsed.hostname or not parsed.path or parsed.path == "/":
            raise ValueError("DATABASE_URL must include a host and database name")

        return raw

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def parse_cors_origins(cls, value: object) -> list[str]:
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return []
            if stripped.startswith("["):
                loaded = json.loads(stripped)
                if not isinstance(loaded, list):
                    raise ValueError("CORS_ORIGINS JSON value must be a list")
                return [str(item).strip() for item in loaded if str(item).strip()]
            return [origin.strip() for origin in stripped.split(",") if origin.strip()]
        raise ValueError("CORS_ORIGINS must be a list or comma-separated string")

    @field_validator("SESSION_COOKIE_SAMESITE", mode="before")
    @classmethod
    def normalize_samesite(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator("SESSION_COOKIE_DOMAIN", mode="before")
    @classmethod
    def normalize_cookie_domain(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @property
    def effective_cookie_secure(self) -> bool:
        """Use Secure cookies by default in staging/production unless overridden."""
        if self.SESSION_COOKIE_SECURE is not None:
            return self.SESSION_COOKIE_SECURE
        return self.ENVIRONMENT in {"staging", "production"}

    @property
    def effective_api_key_pepper(self) -> str:
        """Return configured API_KEY_PEPPER, or a dev/test-only fallback outside production."""
        if self.API_KEY_PEPPER is not None:
            return self.API_KEY_PEPPER.get_secret_value()
        if self.ENVIRONMENT in {"development", "test"}:
            return "contextvault-dev-only-api-key-pepper"
        raise ValueError("API_KEY_PEPPER must be set in staging and production")

    @model_validator(mode="after")
    def validate_production_constraints(self) -> "Settings":
        if self.SESSION_COOKIE_SAMESITE == "none" and not self.effective_cookie_secure:
            raise ValueError("SESSION_COOKIE_SAMESITE='none' requires secure cookies")

        if self.ENVIRONMENT != "production":
            return self

        if self.DEBUG:
            raise ValueError("DEBUG must be false in production")

        if self.SESSION_COOKIE_SECURE is False:
            raise ValueError("SESSION_COOKIE_SECURE cannot be false in production")

        if "*" in self.CORS_ORIGINS:
            raise ValueError("Wildcard '*' is not allowed in CORS_ORIGINS in production")

        for field_name in ("SECRET_KEY", "JWT_SECRET_KEY", "API_KEY_PEPPER"):
            secret = getattr(self, field_name)
            if secret is None:
                raise ValueError(f"{field_name} must be set in production")
            raw_secret = secret.get_secret_value().strip()
            if len(raw_secret) < 32 or raw_secret.startswith(_PLACEHOLDER_PREFIXES):
                raise ValueError(
                    f"{field_name} must be a non-placeholder secret of at least 32 characters"
                )

        return self


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
