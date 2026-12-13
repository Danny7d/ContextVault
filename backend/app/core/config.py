import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlparse

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = BACKEND_DIR.parent

_PLACEHOLDER_PREFIXES = ("replace-with-", "change-me-", "your-")
_DEV_JWT_SECRET_FALLBACK = "contextvault-dev-only-jwt-secret-key"
_DEV_API_KEY_PEPPER_FALLBACK = "contextvault-dev-only-api-key-pepper"

_GENERATED_SECRET_RE = re.compile(r"[0-9a-f]{64}")


def _is_generated_secret_format(value: str) -> bool:
    """Require the canonical 32-byte lowercase hex format from `openssl rand -hex 32`."""
    if _GENERATED_SECRET_RE.fullmatch(value) is None or len(set(value)) < 8:
        return False
    # Reject obvious fixed patterns even when they have the right encoding and length.
    return not any(
        all(value[index] == value[index % period] for index in range(len(value)))
        for period in range(1, 17)
    )


class Settings(BaseSettings):
    """Application settings validated from environment variables and .env files."""

    model_config = SettingsConfigDict(
        env_file=(REPO_ROOT / ".env", BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    APP_NAME: str = "ContextVault API"
    # No default: the environment must be configured explicitly so a deployment
    # cannot silently run with development fallbacks and relaxed validation.
    ENVIRONMENT: Literal["development", "test", "staging", "production"]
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

    # Security secrets (enforced as strong, non-placeholder values in production)
    SECRET_KEY: SecretStr | None = None
    JWT_SECRET_KEY: SecretStr | None = None
    API_KEY_PEPPER: SecretStr | None = None
    # Optional previous pepper accepted only for verifying existing API keys
    # during a controlled rotation. New keys are always issued with API_KEY_PEPPER.
    API_KEY_PEPPER_PREVIOUS: SecretStr | None = None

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

    # When true, all /v1/memories endpoints require a valid X-Subject-Token
    # customer-scoped token; API-key-only requests are rejected with 401.
    REQUIRE_SUBJECT_TOKEN: bool = False

    # Canonical externally visible MCP resource URL (used for OAuth discovery and
    # audience validation; do not derive this from an untrusted Host header).
    MCP_PUBLIC_URL: str | None = None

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
    # Write-time near-duplicate detection: cosine similarity at or above this
    # threshold returns the existing memory instead of inserting a copy.
    # Set to 0 to disable deduplication.
    MEMORY_DEDUPE_SIMILARITY: float = Field(default=0.95, ge=0.0, le=1.0)

    # Hybrid retrieval & RRF ranking (ADR-014)
    HYBRID_SEARCH_VECTOR_CANDIDATES: int = Field(default=100, ge=1, le=500)
    HYBRID_SEARCH_LEXICAL_CANDIDATES: int = Field(default=100, ge=1, le=500)
    HYBRID_SEARCH_RRF_K: int = Field(default=60, ge=1, le=1000)
    HYBRID_SEARCH_HNSW_EF_SEARCH: int = Field(default=100, ge=1, le=1000)
    HYBRID_SEARCH_HNSW_ITERATIVE_SCAN: Literal["off", "relaxed_order", "strict_order"] = (
        "relaxed_order"
    )

    # Customer-scoped subject tokens (short-lived HS256 JWTs bound to agent + namespaces)
    SUBJECT_TOKEN_TTL_SECONDS: int = Field(default=900, ge=60, le=86400)
    SUBJECT_TOKEN_MAX_TTL_SECONDS: int = Field(default=3600, ge=60, le=86400)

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

    @field_validator("MCP_PUBLIC_URL", mode="before")
    @classmethod
    def validate_mcp_public_url(cls, value: object) -> object:
        if value is None:
            return None
        if not isinstance(value, str) or not value.strip():
            raise ValueError("MCP_PUBLIC_URL must be an absolute HTTPS URL")
        normalized = value.strip().rstrip("/")
        parsed = urlparse(normalized)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.path != "/mcp"
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("MCP_PUBLIC_URL must be an HTTPS origin ending at /mcp")
        return normalized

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
            return _DEV_API_KEY_PEPPER_FALLBACK
        raise ValueError("API_KEY_PEPPER must be set in staging and production")

    @property
    def api_key_pepper_candidates(self) -> tuple[str, ...]:
        """Peppers accepted when verifying API keys: current first, then previous if set."""
        candidates = [self.effective_api_key_pepper]
        if self.API_KEY_PEPPER_PREVIOUS is not None:
            previous = self.API_KEY_PEPPER_PREVIOUS.get_secret_value().strip()
            if previous and previous != candidates[0]:
                candidates.append(previous)
        return tuple(candidates)

    @property
    def effective_jwt_secret(self) -> str:
        """Return configured JWT_SECRET_KEY, or a dev/test-only fallback outside production."""
        if self.JWT_SECRET_KEY is not None:
            return self.JWT_SECRET_KEY.get_secret_value()
        if self.ENVIRONMENT in {"development", "test"}:
            return _DEV_JWT_SECRET_FALLBACK
        raise ValueError("JWT_SECRET_KEY must be set in staging and production")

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

        # Production must never run with unrestricted API-key-only memory access.
        if not self.REQUIRE_SUBJECT_TOKEN:
            raise ValueError("REQUIRE_SUBJECT_TOKEN must be true in production")

        production_secret_values: list[str] = []
        for field_name in ("SECRET_KEY", "JWT_SECRET_KEY", "API_KEY_PEPPER"):
            self._validate_production_secret(field_name, getattr(self, field_name))
            production_secret_values.append(getattr(self, field_name).get_secret_value())
        if self.API_KEY_PEPPER_PREVIOUS is not None:
            self._validate_production_secret(
                "API_KEY_PEPPER_PREVIOUS", self.API_KEY_PEPPER_PREVIOUS
            )
            production_secret_values.append(self.API_KEY_PEPPER_PREVIOUS.get_secret_value())
        if len(set(production_secret_values)) != len(production_secret_values):
            raise ValueError("Production secrets must be independently generated and distinct")

        return self

    @staticmethod
    def _validate_production_secret(field_name: str, secret: SecretStr | None) -> None:
        """Reject missing, placeholder, fallback, or non-generated production secrets.

        Requiring the exact encoding produced from 32 random bytes excludes passphrases
        and arbitrary strings that only happen to meet length/diversity thresholds.
        The operator must still generate values with a CSPRNG; format cannot prove origin.
        Error messages never include the secret value.
        """
        if secret is None:
            raise ValueError(f"{field_name} must be set in production")
        raw_secret = secret.get_secret_value()
        dev_fallbacks = {_DEV_JWT_SECRET_FALLBACK, _DEV_API_KEY_PEPPER_FALLBACK}
        if (
            not _is_generated_secret_format(raw_secret)
            or raw_secret.startswith(_PLACEHOLDER_PREFIXES)
            or raw_secret in dev_fallbacks
        ):
            raise ValueError(
                f"{field_name} must be 64 lowercase hexadecimal characters generated "
                "from 32 random bytes (for example, `openssl rand -hex 32`)"
            )


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
