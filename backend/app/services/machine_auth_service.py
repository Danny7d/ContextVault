import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.core.config import Settings
from app.core.security import (
    parse_api_key_prefix,
    perform_dummy_api_key_check,
    verify_api_key_digest,
)
from app.models.agent import Agent, AgentRateLimitWindow, ApiKey
from app.models.memory import ApiUsageLog
from app.models.user import Application

logger = logging.getLogger(__name__)


class InvalidApiKeyError(Exception):
    """Raised on any Bearer API key validation failure without leaking state."""


@dataclass(frozen=True)
class RateLimitStatus:
    """Outcome of an atomic per-agent fixed-window rate limit check."""

    limit: int
    remaining: int
    reset_epoch: int
    retry_after_seconds: int
    allowed: bool


async def authenticate_agent_api_key(
    db: AsyncSession,
    settings: Settings,
    *,
    raw_api_key: str,
) -> tuple[Application, Agent, ApiKey]:
    """Identify an API key by non-secret prefix and verify its HMAC-SHA256 digest."""
    # Accept the current pepper plus any configured previous pepper so existing
    # keys keep working during a controlled API_KEY_PEPPER rotation.
    peppers = settings.api_key_pepper_candidates
    pepper = peppers[0]
    key_prefix = parse_api_key_prefix(raw_api_key)
    if key_prefix is None:
        perform_dummy_api_key_check(raw_api_key, pepper=pepper)
        raise InvalidApiKeyError("Invalid API key")

    candidates = (
        await db.scalars(
            select(ApiKey)
            .options(selectinload(ApiKey.agent).selectinload(Agent.application))
            .where(ApiKey.key_prefix == key_prefix)
        )
    ).all()

    if not candidates:
        perform_dummy_api_key_check(raw_api_key, pepper=pepper)
        raise InvalidApiKeyError("Invalid API key")

    matched_key: ApiKey | None = None
    for candidate in candidates:
        if any(
            verify_api_key_digest(raw_api_key, expected_digest=candidate.key_hash, pepper=p)
            for p in peppers
        ):
            matched_key = candidate

    if matched_key is None:
        raise InvalidApiKeyError("Invalid API key")

    now = datetime.now(UTC)
    agent = matched_key.agent
    if (
        matched_key.revoked_at is not None
        or (matched_key.expires_at is not None and matched_key.expires_at <= now)
        or not agent.is_active
    ):
        raise InvalidApiKeyError("Invalid API key")

    should_touch = matched_key.last_used_at is None or (
        (now - matched_key.last_used_at).total_seconds() >= settings.API_KEY_LAST_USED_TOUCH_SECONDS
    )
    if should_touch:
        matched_key.last_used_at = now
        await db.commit()

    return agent.application, agent, matched_key


async def enforce_agent_rate_limit(
    db: AsyncSession,
    settings: Settings,
    *,
    agent_id: uuid.UUID,
) -> RateLimitStatus:
    """Atomically increment and check the per-agent fixed 60-second PostgreSQL window."""
    limit = settings.AGENT_RATE_LIMIT_REQUESTS_PER_MINUTE
    now = datetime.now(UTC)
    window_start = now.replace(second=0, microsecond=0)
    window_end = window_start + timedelta(minutes=1)
    reset_epoch = int(window_end.timestamp())
    retry_after = max(1, reset_epoch - int(now.timestamp()))

    stmt = (
        pg_insert(AgentRateLimitWindow)
        .values(
            agent_id=agent_id,
            window_start=window_start,
            request_count=1,
        )
        .on_conflict_do_update(
            index_elements=["agent_id", "window_start"],
            set_={
                "request_count": func.least(
                    AgentRateLimitWindow.request_count + 1,
                    limit + 1,
                )
            },
        )
        .returning(AgentRateLimitWindow.request_count)
    )
    current_count = (await db.execute(stmt)).scalar_one()
    await db.commit()

    return RateLimitStatus(
        limit=limit,
        remaining=max(0, limit - current_count),
        reset_epoch=reset_epoch,
        retry_after_seconds=retry_after,
        allowed=current_count <= limit,
    )


async def record_api_usage_log(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    application_id: uuid.UUID,
    agent_id: uuid.UUID,
    api_key_id: uuid.UUID,
    method: str,
    path: str,
    status_code: int,
    latency_ms: int,
) -> None:
    """Persist a machine API usage log record in an independent short-lived transaction."""
    try:
        async with session_factory() as log_session:
            log_session.add(
                ApiUsageLog(
                    application_id=application_id,
                    agent_id=agent_id,
                    api_key_id=api_key_id,
                    method=method[:16],
                    path=path[:255],
                    status_code=status_code,
                    latency_ms=max(0, latency_ms),
                )
            )
            await log_session.commit()
    except Exception as exc:
        logger.warning("Failed to persist api_usage_log entry: %s", exc)
