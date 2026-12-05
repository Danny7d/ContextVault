from dataclasses import dataclass
from typing import Annotated
from urllib.parse import urlparse

from fastapi import Depends, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.database import get_db
from app.core.security import constant_time_equals, hash_token
from app.models.user import User, UserSession
from app.services.auth_service import (
    InactiveAccountError,
    InvalidSessionError,
    resolve_active_session,
)


@dataclass(frozen=True)
class AuthContext:
    """Authenticated user and active server-side session."""

    user: User
    session: UserSession


def get_request_settings(request: Request) -> Settings:
    """Retrieve active Settings attached to FastAPI application state."""
    return request.app.state.settings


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
