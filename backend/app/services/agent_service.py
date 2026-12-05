import logging
import uuid
from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import Settings
from app.core.security import generate_api_key_parts, hmac_hash_api_key
from app.models.agent import Agent, AgentNamespacePermission, ApiKey, Namespace
from app.models.user import Application
from app.services.application_service import get_owned_application
from app.services.namespace_service import get_owned_namespace

logger = logging.getLogger(__name__)

NamespaceOperation = Literal["read", "write", "delete"]

_OPERATION_FLAG: dict[NamespaceOperation, str] = {
    "read": "can_read",
    "write": "can_write",
    "delete": "can_delete",
}


class AgentNotFoundError(Exception):
    """Raised when an agent does not exist or is not owned by the user."""


class DuplicateAgentNameError(Exception):
    """Raised when an agent name already exists within the same application."""


class CrossApplicationPermissionError(Exception):
    """Raised when attempting to link an agent and namespace from different applications."""


class PermissionNotFoundError(Exception):
    """Raised when deleting a nonexistent agent-namespace permission."""


class NamespaceAccessDeniedError(Exception):
    """Raised when an agent lacks explicit permission for a namespace operation."""


class ApiKeyNotFoundError(Exception):
    """Raised when an API key does not exist or is not owned by the user."""


async def create_agent(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    application_id: uuid.UUID,
    name: str,
    description: str | None,
    is_active: bool,
) -> Agent:
    """Create a new agent inside an application owned by `owner_id`."""
    app_record = await get_owned_application(db, owner_id=owner_id, application_id=application_id)
    agent = Agent(
        application_id=app_record.id,
        name=name.strip(),
        description=description,
        is_active=is_active,
    )
    db.add(agent)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise DuplicateAgentNameError(
            "An agent with this name already exists in this application"
        ) from exc

    await db.refresh(agent)
    logger.info("Created agent_id=%s application_id=%s", agent.id, app_record.id)
    return agent


async def list_agents(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    application_id: uuid.UUID,
) -> list[Agent]:
    """List agents belonging to an application owned by `owner_id`."""
    app_record = await get_owned_application(db, owner_id=owner_id, application_id=application_id)
    result = await db.scalars(
        select(Agent)
        .where(Agent.application_id == app_record.id)
        .order_by(Agent.created_at.desc(), Agent.id.desc())
    )
    return list(result.all())


async def get_owned_agent(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    agent_id: uuid.UUID,
) -> Agent:
    """Fetch an agent only if its parent application is owned by `owner_id`."""
    agent = await db.scalar(
        select(Agent)
        .join(Application, Agent.application_id == Application.id)
        .where(Agent.id == agent_id, Application.user_id == owner_id)
    )
    if agent is None:
        raise AgentNotFoundError("Agent not found")
    return agent


async def update_agent(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    agent_id: uuid.UUID,
    name: str | None,
    description: str | None,
    is_active: bool | None,
    fields_set: set[str],
) -> Agent:
    """Update an owned agent's name, description, or active state."""
    agent = await get_owned_agent(db, owner_id=owner_id, agent_id=agent_id)

    if "name" in fields_set and name is not None:
        agent.name = name
    if "description" in fields_set:
        agent.description = description
    if "is_active" in fields_set and is_active is not None:
        agent.is_active = is_active

    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise DuplicateAgentNameError(
            "An agent with this name already exists in this application"
        ) from exc

    await db.refresh(agent)
    logger.info("Updated agent_id=%s application_id=%s", agent.id, agent.application_id)
    return agent


async def delete_agent(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    agent_id: uuid.UUID,
) -> None:
    """Delete an owned agent following existing FK cascades and SET NULL rules."""
    agent = await get_owned_agent(db, owner_id=owner_id, agent_id=agent_id)
    await db.delete(agent)
    await db.commit()
    logger.info("Deleted agent_id=%s application_id=%s", agent_id, agent.application_id)


async def upsert_agent_namespace_permission(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    agent_id: uuid.UUID,
    namespace_id: uuid.UUID,
    can_read: bool,
    can_write: bool,
    can_delete: bool,
) -> AgentNamespacePermission:
    """Set explicit permissions for an agent on a namespace in the same owned application."""
    agent = await get_owned_agent(db, owner_id=owner_id, agent_id=agent_id)
    namespace = await get_owned_namespace(db, owner_id=owner_id, namespace_id=namespace_id)

    if agent.application_id != namespace.application_id:
        raise CrossApplicationPermissionError(
            "Agent and namespace must belong to the same application"
        )

    stmt = (
        pg_insert(AgentNamespacePermission)
        .values(
            application_id=agent.application_id,
            agent_id=agent.id,
            namespace_id=namespace.id,
            can_read=can_read,
            can_write=can_write,
            can_delete=can_delete,
        )
        .on_conflict_do_update(
            index_elements=["agent_id", "namespace_id"],
            set_={
                "can_read": can_read,
                "can_write": can_write,
                "can_delete": can_delete,
                "updated_at": func.now(),
            },
        )
        .returning(AgentNamespacePermission.id)
    )
    perm_id = (await db.execute(stmt)).scalar_one()
    await db.commit()

    perm = await db.scalar(
        select(AgentNamespacePermission)
        .options(selectinload(AgentNamespacePermission.namespace))
        .where(AgentNamespacePermission.id == perm_id)
    )
    assert perm is not None
    logger.info(
        "Set permission_id=%s agent_id=%s namespace_id=%s",
        perm.id,
        agent.id,
        namespace.id,
    )
    return perm


async def list_permissions_for_agent(
    db: AsyncSession,
    *,
    agent_id: uuid.UUID,
) -> list[AgentNamespacePermission]:
    """Return all explicit namespace permissions assigned to an agent."""
    result = await db.scalars(
        select(AgentNamespacePermission)
        .options(selectinload(AgentNamespacePermission.namespace))
        .where(AgentNamespacePermission.agent_id == agent_id)
        .order_by(AgentNamespacePermission.created_at.asc(), AgentNamespacePermission.id.asc())
    )
    return list(result.all())


async def list_agent_permissions(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    agent_id: uuid.UUID,
) -> list[AgentNamespacePermission]:
    """Return explicit namespace permissions for an owned agent."""
    agent = await get_owned_agent(db, owner_id=owner_id, agent_id=agent_id)
    return await list_permissions_for_agent(db, agent_id=agent.id)


async def delete_agent_namespace_permission(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    agent_id: uuid.UUID,
    namespace_id: uuid.UUID,
) -> None:
    """Revoke an agent's explicit permission on a namespace."""
    agent = await get_owned_agent(db, owner_id=owner_id, agent_id=agent_id)
    namespace = await get_owned_namespace(db, owner_id=owner_id, namespace_id=namespace_id)

    if agent.application_id != namespace.application_id:
        raise CrossApplicationPermissionError(
            "Agent and namespace must belong to the same application"
        )

    perm = await db.scalar(
        select(AgentNamespacePermission)
        .where(
            AgentNamespacePermission.agent_id == agent.id,
            AgentNamespacePermission.namespace_id == namespace.id,
            AgentNamespacePermission.application_id == agent.application_id,
        )
        .execution_options(populate_existing=True)
    )
    if perm is None:
        raise PermissionNotFoundError("Permission not found")

    await db.delete(perm)
    await db.commit()
    logger.info("Revoked permission agent_id=%s namespace_id=%s", agent.id, namespace.id)


async def authorize_namespace_access(
    db: AsyncSession,
    *,
    agent: Agent,
    namespace: Namespace,
    operation: NamespaceOperation,
) -> AgentNamespacePermission:
    """Verify active agent, same-application tenant boundary, and explicit operation flag."""
    if not agent.is_active or agent.application_id != namespace.application_id:
        raise NamespaceAccessDeniedError("Agent is not authorized for this namespace")

    perm = await db.scalar(
        select(AgentNamespacePermission)
        .where(
            AgentNamespacePermission.agent_id == agent.id,
            AgentNamespacePermission.namespace_id == namespace.id,
            AgentNamespacePermission.application_id == agent.application_id,
        )
        .execution_options(populate_existing=True)
    )
    if perm is None:
        raise NamespaceAccessDeniedError("Agent lacks permission for this namespace")

    flag_attr = _OPERATION_FLAG.get(operation)
    if flag_attr is None:
        raise ValueError(f"Unsupported namespace operation: {operation}")
    if not getattr(perm, flag_attr):
        raise NamespaceAccessDeniedError(f"Agent lacks {operation} permission for this namespace")

    return perm


async def create_api_key(
    db: AsyncSession,
    settings: Settings,
    *,
    owner_id: uuid.UUID,
    agent_id: uuid.UUID,
    name: str,
    expires_at: datetime | None,
) -> tuple[ApiKey, str]:
    """Issue a new API key for an owned agent, returning `(record, raw_key_once)`."""
    agent = await get_owned_agent(db, owner_id=owner_id, agent_id=agent_id)
    raw_key, key_prefix = generate_api_key_parts()
    key_hash = hmac_hash_api_key(raw_key, pepper=settings.effective_api_key_pepper)

    api_key = ApiKey(
        application_id=agent.application_id,
        agent_id=agent.id,
        name=name.strip(),
        key_prefix=key_prefix,
        key_hash=key_hash,
        expires_at=expires_at,
    )
    db.add(api_key)
    await db.commit()
    await db.refresh(api_key)
    logger.info("Issued api_key_id=%s agent_id=%s", api_key.id, agent.id)
    return api_key, raw_key


async def list_agent_api_keys(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    agent_id: uuid.UUID,
) -> list[ApiKey]:
    """List non-secret API key records belonging to an owned agent."""
    agent = await get_owned_agent(db, owner_id=owner_id, agent_id=agent_id)
    result = await db.scalars(
        select(ApiKey)
        .where(ApiKey.agent_id == agent.id)
        .order_by(ApiKey.created_at.desc(), ApiKey.id.desc())
    )
    return list(result.all())


async def get_owned_api_key(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    key_id: uuid.UUID,
) -> ApiKey:
    """Fetch an API key only if its agent's application is owned by `owner_id`."""
    api_key = await db.scalar(
        select(ApiKey)
        .join(Agent, ApiKey.agent_id == Agent.id)
        .join(Application, Agent.application_id == Application.id)
        .where(ApiKey.id == key_id, Application.user_id == owner_id)
    )
    if api_key is None:
        raise ApiKeyNotFoundError("API key not found")
    return api_key


async def revoke_api_key(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    key_id: uuid.UUID,
) -> ApiKey:
    """Revoke an owned API key immediately while preserving audit linkage."""
    api_key = await get_owned_api_key(db, owner_id=owner_id, key_id=key_id)
    if api_key.revoked_at is None:
        api_key.revoked_at = datetime.now(UTC)
        await db.commit()
        await db.refresh(api_key)
        logger.info("Revoked api_key_id=%s agent_id=%s", api_key.id, api_key.agent_id)
    return api_key
