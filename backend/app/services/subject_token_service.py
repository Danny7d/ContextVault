import logging
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

import jwt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.models.agent import Agent, AgentNamespacePermission, ApiKey, Namespace

logger = logging.getLogger(__name__)

SUBJECT_TOKEN_TYPE = "cv_subject_token"
SUBJECT_TOKEN_ISSUER = "contextvault"
SUBJECT_TOKEN_ALGORITHM = "HS256"
SUBJECT_TOKEN_OPERATIONS: tuple[str, ...] = ("read", "write", "delete")
MAX_SUBJECT_TOKEN_NAMESPACES = 64

SubjectOperation = Literal["read", "write", "delete"]

_OPERATION_PERMISSION_FLAG = {
    "read": "can_read",
    "write": "can_write",
    "delete": "can_delete",
}


class SubjectTokenError(Exception):
    """Base error for customer-scoped subject token issuance and verification."""


class InvalidSubjectTokenError(SubjectTokenError):
    """Raised on any subject token validation failure without leaking claim details."""


class SubjectTokenRequestError(Exception):
    """Raised when a token issuance request violates input constraints (HTTP 422)."""


class SubjectTokenNamespaceNotFoundError(Exception):
    """Raised when a requested namespace is missing or outside the agent's application."""


class SubjectTokenPermissionDeniedError(Exception):
    """Raised when the agent lacks namespace permissions required by the request."""


@dataclass(frozen=True)
class SubjectScope:
    """Verified authorization scope extracted from a customer-scoped subject token."""

    subject_id: str
    namespace_ids: frozenset[uuid.UUID]
    operations: frozenset[str]
    include_shared: bool
    token_id: str
    expires_at: datetime


@dataclass(frozen=True)
class IssuedSubjectToken:
    """Result of a successful token issuance (raw token is returned exactly once)."""

    subject_token: str
    subject_id: str
    application_id: uuid.UUID
    agent_id: uuid.UUID
    api_key_id: uuid.UUID
    namespace_ids: tuple[uuid.UUID, ...]
    operations: tuple[str, ...]
    include_shared: bool
    issued_at: datetime
    expires_at: datetime
    expires_in: int


def _normalize_operations(operations: list[str] | None) -> frozenset[str]:
    """Default to read+write only when omitted; an explicit empty list is rejected."""
    requested = ["read", "write"] if operations is None else list(operations)
    cleaned = frozenset(op.strip() for op in requested)
    if not cleaned or not cleaned.issubset(SUBJECT_TOKEN_OPERATIONS):
        raise SubjectTokenRequestError(
            "operations must be a non-empty subset of ['read', 'write', 'delete']"
        )
    return cleaned


async def issue_subject_token_for_agent(
    db: AsyncSession,
    settings: Settings,
    *,
    agent: Agent,
    api_key: ApiKey,
    subject_id: str,
    namespace_ids: list[uuid.UUID],
    operations: list[str] | None,
    include_shared: bool,
    ttl_seconds: int | None,
) -> IssuedSubjectToken:
    """Validate the requested scope against the agent's permissions and mint a signed token.

    The trusted application backend is responsible for authenticating its own end users;
    ContextVault only binds the caller-supplied `subject_id` to the issuing agent, never
    exceeding that agent's explicit namespace permissions.
    """
    if not agent.is_active:
        raise SubjectTokenPermissionDeniedError("Agent is inactive")

    granted_operations = _normalize_operations(operations)

    cleaned_namespace_ids = list(dict.fromkeys(namespace_ids))
    if not cleaned_namespace_ids or len(cleaned_namespace_ids) > MAX_SUBJECT_TOKEN_NAMESPACES:
        raise SubjectTokenRequestError(
            f"namespace_ids must contain between 1 and {MAX_SUBJECT_TOKEN_NAMESPACES} entries"
        )

    ttl = ttl_seconds if ttl_seconds is not None else settings.SUBJECT_TOKEN_TTL_SECONDS
    if ttl > settings.SUBJECT_TOKEN_MAX_TTL_SECONDS:
        raise SubjectTokenRequestError(
            f"ttl_seconds must be at most {settings.SUBJECT_TOKEN_MAX_TTL_SECONDS}"
        )

    namespaces = (
        await db.scalars(
            select(Namespace).where(
                Namespace.id.in_(cleaned_namespace_ids),
                Namespace.application_id == agent.application_id,
            )
        )
    ).all()
    found_ids = {ns.id for ns in namespaces}
    if any(ns_id not in found_ids for ns_id in cleaned_namespace_ids):
        raise SubjectTokenNamespaceNotFoundError("Namespace not found")

    permissions = (
        await db.scalars(
            select(AgentNamespacePermission).where(
                AgentNamespacePermission.agent_id == agent.id,
                AgentNamespacePermission.application_id == agent.application_id,
                AgentNamespacePermission.namespace_id.in_(cleaned_namespace_ids),
            )
        )
    ).all()
    permission_by_namespace = {perm.namespace_id: perm for perm in permissions}

    for ns_id in cleaned_namespace_ids:
        perm = permission_by_namespace.get(ns_id)
        if perm is None or not perm.can_read:
            raise SubjectTokenPermissionDeniedError(
                "Agent lacks read permission for a requested namespace"
            )
        for operation in sorted(granted_operations):
            flag = _OPERATION_PERMISSION_FLAG[operation]
            if not getattr(perm, flag):
                raise SubjectTokenPermissionDeniedError(
                    f"Agent lacks {operation} permission for a requested namespace"
                )

    now = datetime.now(UTC)
    expires_at = now + timedelta(seconds=ttl)
    token_id = secrets.token_urlsafe(16)

    claims = {
        "iss": SUBJECT_TOKEN_ISSUER,
        "typ": SUBJECT_TOKEN_TYPE,
        "sub": subject_id,
        "aid": str(agent.application_id),
        "agt": str(agent.id),
        "akid": str(api_key.id),
        "ns": [str(ns_id) for ns_id in cleaned_namespace_ids],
        "ops": sorted(granted_operations),
        "shared": include_shared,
        "jti": token_id,
        "iat": now,
        "exp": expires_at,
    }
    raw_token = jwt.encode(
        claims,
        settings.effective_jwt_secret,
        algorithm=SUBJECT_TOKEN_ALGORITHM,
    )

    logger.info(
        "Issued subject token jti=%s agent_id=%s application_id=%s namespaces=%s",
        token_id,
        agent.id,
        agent.application_id,
        len(cleaned_namespace_ids),
    )

    return IssuedSubjectToken(
        subject_token=raw_token,
        subject_id=subject_id,
        application_id=agent.application_id,
        agent_id=agent.id,
        api_key_id=api_key.id,
        namespace_ids=tuple(cleaned_namespace_ids),
        operations=tuple(sorted(granted_operations)),
        include_shared=include_shared,
        issued_at=now,
        expires_at=expires_at,
        expires_in=ttl,
    )


def verify_subject_token(
    settings: Settings,
    raw_token: str,
    *,
    application_id: uuid.UUID,
    agent_id: uuid.UUID,
    api_key_id: uuid.UUID,
) -> SubjectScope:
    """Verify signature, expiry, issuer, type, and agent/application/key binding."""
    try:
        claims = jwt.decode(
            raw_token,
            settings.effective_jwt_secret,
            algorithms=[SUBJECT_TOKEN_ALGORITHM],
            issuer=SUBJECT_TOKEN_ISSUER,
            options={
                "require": [
                    "iss",
                    "typ",
                    "sub",
                    "aid",
                    "agt",
                    "akid",
                    "ns",
                    "ops",
                    "shared",
                    "jti",
                    "iat",
                    "exp",
                ],
            },
        )
    except jwt.PyJWTError as exc:
        raise InvalidSubjectTokenError("Invalid subject token") from exc

    if claims.get("typ") != SUBJECT_TOKEN_TYPE:
        raise InvalidSubjectTokenError("Invalid subject token")
    if claims.get("aid") != str(application_id) or claims.get("agt") != str(agent_id):
        raise InvalidSubjectTokenError("Invalid subject token")
    # The token is bound to the exact API key that minted it: presenting a different
    # key — even another valid key of the same agent — must not reuse the token.
    akid = claims.get("akid")
    if not isinstance(akid, str) or akid != str(api_key_id):
        raise InvalidSubjectTokenError("Invalid subject token")

    subject_id = claims.get("sub")
    if not isinstance(subject_id, str) or not subject_id.strip() or len(subject_id) > 255:
        raise InvalidSubjectTokenError("Invalid subject token")

    raw_namespaces = claims.get("ns")
    if (
        not isinstance(raw_namespaces, list)
        or not raw_namespaces
        or len(raw_namespaces) > MAX_SUBJECT_TOKEN_NAMESPACES
    ):
        raise InvalidSubjectTokenError("Invalid subject token")
    try:
        namespace_ids = frozenset(uuid.UUID(str(item)) for item in raw_namespaces)
    except (ValueError, AttributeError, TypeError) as exc:
        raise InvalidSubjectTokenError("Invalid subject token") from exc

    raw_operations = claims.get("ops")
    if (
        not isinstance(raw_operations, list)
        or not raw_operations
        or not set(raw_operations).issubset(SUBJECT_TOKEN_OPERATIONS)
    ):
        raise InvalidSubjectTokenError("Invalid subject token")

    include_shared = claims.get("shared")
    if not isinstance(include_shared, bool):
        raise InvalidSubjectTokenError("Invalid subject token")

    token_id = claims.get("jti")
    if not isinstance(token_id, str) or not token_id:
        raise InvalidSubjectTokenError("Invalid subject token")

    try:
        expires_at = datetime.fromtimestamp(int(claims["exp"]), tz=UTC)
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise InvalidSubjectTokenError("Invalid subject token") from exc

    return SubjectScope(
        subject_id=subject_id.strip(),
        namespace_ids=namespace_ids,
        operations=frozenset(str(op) for op in raw_operations),
        include_shared=include_shared,
        token_id=token_id,
        expires_at=expires_at,
    )
