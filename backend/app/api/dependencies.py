import uuid
from dataclasses import dataclass
from typing import Annotated
from urllib.parse import urlparse

from fastapi import Depends, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.database import get_db
from app.core.security import constant_time_equals, hash_token
from app.models.agent import Agent, ApiKey
from app.models.user import Application, User, UserSession
from app.services.auth_service import (
    InactiveAccountError,
    InvalidSessionError,
    resolve_active_session,
)
from app.services.embedding_service import EmbeddingProvider, get_embedding_provider
from app.services.machine_auth_service import (
    InvalidApiKeyError,
    RateLimitStatus,
    authenticate_agent_api_key,
    enforce_agent_rate_limit,
)
from app.services.subject_token_service import (
    InvalidSubjectTokenError,
    SubjectScope,
    verify_subject_token,
)


@dataclass(frozen=True)
class AuthContext:
    """Authenticated user and active server-side session."""

    user: User
    session: UserSession


@dataclass(frozen=True)
class AgentContext:
    """Authenticated machine agent identity, owning application, and API key."""

    application: Application
    agent: Agent
    api_key: ApiKey
    application_id: uuid.UUID
    agent_id: uuid.UUID
    api_key_id: uuid.UUID
    rate_limit: RateLimitStatus | None = None


def get_request_settings(request: Request) -> Settings:
    """Retrieve active Settings attached to FastAPI application state."""
    return request.app.state.settings


def get_request_embedding_provider(request: Request) -> EmbeddingProvider:
    """Return app-level embedding provider override if set, else construct from settings."""
    override = getattr(request.app.state, "embedding_provider", None)
    if override is not None:
        return override
    return get_embedding_provider(get_request_settings(request))


def set_auth_cookies(
    response: Response,
    settings: Settings,
    *,
    raw_session_token: str,
    raw_csrf_token: str,
) -> None:
    """Attach HttpOnly session cookie and companion CSRF cookie to the response."""
    max_age_seconds = settings.SESSION_TTL_HOURS * 3600
    cookie_kwargs: dict[str, object] = {
        "max_age": max_age_seconds,
        "path": "/",
        "secure": settings.effective_cookie_secure,
        "samesite": settings.SESSION_COOKIE_SAMESITE,
    }
    if settings.SESSION_COOKIE_DOMAIN:
        cookie_kwargs["domain"] = settings.SESSION_COOKIE_DOMAIN

    response.set_cookie(
        key=settings.SESSION_COOKIE_NAME,
        value=raw_session_token,
        httponly=True,
        **cookie_kwargs,  # type: ignore[arg-type]
    )
    set_csrf_cookie(response, settings, raw_csrf_token=raw_csrf_token)


def set_csrf_cookie(
    response: Response,
    settings: Settings,
    *,
    raw_csrf_token: str,
) -> None:
    """Attach or refresh the CSRF cookie without modifying the session cookie."""
    max_age_seconds = settings.SESSION_TTL_HOURS * 3600
    cookie_kwargs: dict[str, object] = {
        "max_age": max_age_seconds,
        "path": "/",
        "secure": settings.effective_cookie_secure,
        "samesite": settings.SESSION_COOKIE_SAMESITE,
        "httponly": False,
    }
    if settings.SESSION_COOKIE_DOMAIN:
        cookie_kwargs["domain"] = settings.SESSION_COOKIE_DOMAIN

    response.set_cookie(
        key=settings.CSRF_COOKIE_NAME,
        value=raw_csrf_token,
        **cookie_kwargs,  # type: ignore[arg-type]
    )


def clear_auth_cookies(response: Response, settings: Settings) -> None:
    """Clear both session and CSRF cookies from the client."""
    delete_kwargs: dict[str, object] = {
        "path": "/",
        "secure": settings.effective_cookie_secure,
        "samesite": settings.SESSION_COOKIE_SAMESITE,
    }
    if settings.SESSION_COOKIE_DOMAIN:
        delete_kwargs["domain"] = settings.SESSION_COOKIE_DOMAIN

    response.delete_cookie(
        key=settings.SESSION_COOKIE_NAME,
        httponly=True,
        **delete_kwargs,  # type: ignore[arg-type]
    )
    response.delete_cookie(
        key=settings.CSRF_COOKIE_NAME,
        httponly=False,
        **delete_kwargs,  # type: ignore[arg-type]
    )


def validate_request_origin(request: Request, settings: Settings) -> None:
    """Reject cross-origin browser requests whose Origin or Referer is not explicitly allowed."""
    allowed_origins = {origin.strip().rstrip("/").lower() for origin in settings.CORS_ORIGINS}
    request_origin = f"{request.url.scheme}://{request.url.netloc}".lower()
    allowed_origins.add(request_origin)

    raw_origin = request.headers.get("origin")
    if raw_origin is not None:
        normalized_origin = raw_origin.strip().rstrip("/").lower()
        if normalized_origin not in allowed_origins:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Untrusted request origin",
            )
        return

    raw_referer = request.headers.get("referer")
    if raw_referer is not None:
        parsed = urlparse(raw_referer.strip())
        if not parsed.scheme or not parsed.netloc:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Untrusted request origin",
            )
        referer_origin = f"{parsed.scheme}://{parsed.netloc}".lower()
        if referer_origin not in allowed_origins:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Untrusted request origin",
            )


DbSession = Annotated[AsyncSession, Depends(get_db)]


async def get_auth_context(
    request: Request,
    db: DbSession,
) -> AuthContext:
    """Resolve and validate the current human user from the HttpOnly session cookie."""
    settings = get_request_settings(request)
    raw_session_token = request.cookies.get(settings.SESSION_COOKIE_NAME)
    if not raw_session_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )

    try:
        user_session, user = await resolve_active_session(
            db, settings, raw_session_token=raw_session_token
        )
    except InvalidSessionError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired session",
        ) from exc
    except InactiveAccountError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is inactive",
        ) from exc

    return AuthContext(user=user, session=user_session)


CurrentAuth = Annotated[AuthContext, Depends(get_auth_context)]


async def require_csrf(
    request: Request,
    auth: CurrentAuth,
) -> AuthContext:
    """Enforce Origin and session-bound double-submit CSRF checks on state-changing routes."""
    settings = get_request_settings(request)
    validate_request_origin(request, settings)

    header_csrf = request.headers.get(settings.CSRF_HEADER_NAME)
    if not header_csrf:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Missing CSRF token",
        )

    cookie_csrf = request.cookies.get(settings.CSRF_COOKIE_NAME)
    if not cookie_csrf:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Missing CSRF cookie",
        )

    if not constant_time_equals(cookie_csrf, header_csrf) or not constant_time_equals(
        auth.session.csrf_token_hash, hash_token(header_csrf)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid CSRF token",
        )

    return auth


CsrfAuth = Annotated[AuthContext, Depends(require_csrf)]


def _extract_bearer_token(request: Request) -> str:
    auth_header = request.headers.get("authorization")
    if not auth_header:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key",
            headers={"WWW-Authenticate": "Bearer"},
        )
    parts = auth_header.split()
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1]:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return parts[1]


async def get_agent_context(
    request: Request,
    response: Response,
    db: DbSession,
) -> AgentContext:
    """Authenticate a machine client exclusively via Authorization Bearer API key."""
    settings = get_request_settings(request)
    raw_api_key = _extract_bearer_token(request)

    try:
        application, agent, api_key = await authenticate_agent_api_key(
            db,
            settings,
            raw_api_key=raw_api_key,
        )
    except InvalidApiKeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    agent_ctx = AgentContext(
        application=application,
        agent=agent,
        api_key=api_key,
        application_id=application.id,
        agent_id=agent.id,
        api_key_id=api_key.id,
    )
    request.state.agent_auth_context = agent_ctx

    rate_limit: RateLimitStatus | None = None
    if settings.AGENT_RATE_LIMIT_ENABLED:
        rate_limit = await enforce_agent_rate_limit(db, settings, agent_id=agent.id)
        request.state.rate_limit_status = rate_limit
        rate_headers = {
            "X-RateLimit-Limit": str(rate_limit.limit),
            "X-RateLimit-Remaining": str(rate_limit.remaining),
            "X-RateLimit-Reset": str(rate_limit.reset_epoch),
        }
        if not rate_limit.allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Rate limit exceeded",
                headers={
                    **rate_headers,
                    "Retry-After": str(rate_limit.retry_after_seconds),
                },
            )
        for header_name, header_val in rate_headers.items():
            response.headers[header_name] = header_val

    final_ctx = AgentContext(
        application=application,
        agent=agent,
        api_key=api_key,
        application_id=agent_ctx.application_id,
        agent_id=agent_ctx.agent_id,
        api_key_id=agent_ctx.api_key_id,
        rate_limit=rate_limit,
    )
    request.state.agent_auth_context = final_ctx
    return final_ctx


CurrentAgent = Annotated[AgentContext, Depends(get_agent_context)]

SUBJECT_TOKEN_HEADER = "X-Subject-Token"


async def get_subject_scope(
    request: Request,
    agent_ctx: CurrentAgent,
) -> SubjectScope | None:
    """Resolve an optional customer-scoped subject token bound to the authenticated agent.

    When the `X-Subject-Token` header is present it must be a valid, unexpired token
    minted for this exact application/agent/API-key combination; identity is never
    taken from request bodies, query parameters, or other headers. When
    `REQUIRE_SUBJECT_TOKEN` is enabled, a missing token is an authentication error.
    """
    settings = get_request_settings(request)
    raw_token = request.headers.get(SUBJECT_TOKEN_HEADER)
    if raw_token is None:
        if settings.REQUIRE_SUBJECT_TOKEN:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Subject token required",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return None

    token = raw_token.strip()
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid subject token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        return verify_subject_token(
            settings,
            token,
            application_id=agent_ctx.application_id,
            agent_id=agent_ctx.agent_id,
            api_key_id=agent_ctx.api_key_id,
        )
    except InvalidSubjectTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid subject token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


CurrentSubjectScope = Annotated[SubjectScope | None, Depends(get_subject_scope)]
