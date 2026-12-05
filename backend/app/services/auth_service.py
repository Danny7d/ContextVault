import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import Settings
from app.core.security import (
    constant_time_equals,
    generate_opaque_token,
    hash_password,
    hash_token,
    normalize_email,
    verify_dummy_password,
    verify_password,
)
from app.models.user import User, UserSession

logger = logging.getLogger(__name__)


class EmailAlreadyRegisteredError(Exception):
    """Raised when attempting to register with an email that already exists."""


class InvalidCredentialsError(Exception):
    """Raised on login failure without leaking whether the email exists."""


class InvalidSessionError(Exception):
    """Raised when a session cookie is missing, unknown, expired, or revoked."""


class InactiveAccountError(Exception):
    """Raised when an authenticated session belongs to a deactivated user."""


async def _issue_session(
    db: AsyncSession, settings: Settings, *, user: User
) -> tuple[UserSession, str, str]:
    now = datetime.now(UTC)
    expires_at = now + timedelta(hours=settings.SESSION_TTL_HOURS)
    raw_session_token = generate_opaque_token()
    raw_csrf_token = generate_opaque_token()

    user_session = UserSession(
        user_id=user.id,
        token_hash=hash_token(raw_session_token),
        csrf_token_hash=hash_token(raw_csrf_token),
        expires_at=expires_at,
        last_used_at=None,
    )
    db.add(user_session)
    return user_session, raw_session_token, raw_csrf_token


async def register_user(
    db: AsyncSession,
    settings: Settings,
    *,
    email: str,
    password: str,
) -> tuple[User, UserSession, str, str]:
    """Create an active user with an Argon2id hash and an initial server-side session."""
    normalized = normalize_email(email)
    password_hash = await hash_password(password)

    user = User(email=normalized, password_hash=password_hash, is_active=True)
    db.add(user)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise EmailAlreadyRegisteredError("An account with this email already exists") from exc

    user_session, raw_session_token, raw_csrf_token = await _issue_session(db, settings, user=user)
    await db.commit()
    await db.refresh(user)
    logger.info("Registered user_id=%s session_id=%s", user.id, user_session.id)
    return user, user_session, raw_session_token, raw_csrf_token


async def authenticate_user(
    db: AsyncSession,
    settings: Settings,
    *,
    email: str,
    password: str,
) -> tuple[User, UserSession, str, str]:
    """Authenticate credentials using constant-time verification and issue a new session."""
    normalized = normalize_email(email)
    user = await db.scalar(select(User).where(User.email == normalized))
    if user is None:
        await verify_dummy_password(password)
        raise InvalidCredentialsError("Invalid email or password")

    verified, needs_rehash = await verify_password(password, user.password_hash)
    if not verified or not user.is_active:
        raise InvalidCredentialsError("Invalid email or password")

    if needs_rehash:
        user.password_hash = await hash_password(password)

    user_session, raw_session_token, raw_csrf_token = await _issue_session(db, settings, user=user)
    await db.commit()
    await db.refresh(user)
    logger.info("Authenticated user_id=%s session_id=%s", user.id, user_session.id)
    return user, user_session, raw_session_token, raw_csrf_token


async def resolve_active_session(
    db: AsyncSession,
    settings: Settings,
    *,
    raw_session_token: str,
) -> tuple[UserSession, User]:
    """Look up a session by token hash, validate activity/expiry, and touch last_used_at."""
    token_digest = hash_token(raw_session_token)
    user_session = await db.scalar(
        select(UserSession)
        .options(selectinload(UserSession.user))
        .where(UserSession.token_hash == token_digest)
    )
    now = datetime.now(UTC)

    if (
        user_session is None
        or user_session.revoked_at is not None
        or user_session.expires_at <= now
    ):
        raise InvalidSessionError("Invalid or expired session")

    user = user_session.user
    if not user.is_active:
        raise InactiveAccountError("Account is inactive")

    should_touch = user_session.last_used_at is None or (
        (now - user_session.last_used_at).total_seconds()
        >= settings.SESSION_LAST_USED_TOUCH_SECONDS
    )
    if should_touch:
        user_session.last_used_at = now
        await db.commit()

    return user_session, user


async def ensure_csrf_token_for_session(
    db: AsyncSession,
    *,
    user_session: UserSession,
    cookie_csrf: str | None,
) -> tuple[str, bool]:
    """Return the active CSRF token matching the session, rotating if missing or mismatched."""
    if cookie_csrf and constant_time_equals(user_session.csrf_token_hash, hash_token(cookie_csrf)):
        return cookie_csrf, False

    fresh_csrf = generate_opaque_token()
    user_session.csrf_token_hash = hash_token(fresh_csrf)
    await db.commit()
    return fresh_csrf, True


async def revoke_session(db: AsyncSession, *, user_session: UserSession) -> None:
    """Revoke the current server-side session so the cookie can never be reused."""
    user_session.revoked_at = datetime.now(UTC)
    await db.commit()
    logger.info("Revoked session_id=%s user_id=%s", user_session.id, user_session.user_id)
