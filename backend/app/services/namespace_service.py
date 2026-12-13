import logging
import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import slugify_name
from app.models.agent import Agent, AgentNamespacePermission, Namespace
from app.models.user import Application
from app.services.application_service import get_owned_application

logger = logging.getLogger(__name__)


class NamespaceNotFoundError(Exception):
    """Raised when a namespace does not exist or is not owned by the user."""


class DuplicateNamespaceSlugError(Exception):
    """Raised when a namespace slug already exists inside the same application."""


class InvalidNamespaceSlugError(Exception):
    """Raised when a namespace name cannot produce a valid non-empty slug."""


async def create_namespace(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    application_id: uuid.UUID,
    name: str,
    slug: str | None,
    description: str | None,
) -> Namespace:
    """Create a namespace inside an application owned by `owner_id`."""
    app_record = await get_owned_application(db, owner_id=owner_id, application_id=application_id)

    resolved_slug = slug if slug is not None else slugify_name(name)
    if not resolved_slug:
        raise InvalidNamespaceSlugError(
            "Unable to derive a valid slug from name; please provide an explicit slug"
        )

    ns = Namespace(
        application_id=app_record.id,
        name=name.strip(),
        slug=resolved_slug,
        description=description,
    )
    db.add(ns)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise DuplicateNamespaceSlugError(
            "A namespace with this slug already exists in this application"
        ) from exc

    await db.refresh(ns)
    logger.info("Created namespace_id=%s application_id=%s", ns.id, app_record.id)
    return ns


async def list_namespaces(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    application_id: uuid.UUID,
) -> list[Namespace]:
    """List namespaces belonging to an application owned by `owner_id`."""
    app_record = await get_owned_application(db, owner_id=owner_id, application_id=application_id)
    result = await db.scalars(
        select(Namespace)
        .where(Namespace.application_id == app_record.id)
        .order_by(Namespace.created_at.desc(), Namespace.id.desc())
    )
    return list(result.all())


async def list_namespaces_for_agent(
    db: AsyncSession,
    *,
    agent: Agent,
) -> list[tuple[Namespace, AgentNamespacePermission]]:
    """List namespaces the agent holds any permission on, with the permission row."""
    if not agent.is_active:
        return []
    rows = (
        await db.execute(
            select(Namespace, AgentNamespacePermission)
            .join(
                AgentNamespacePermission,
                (AgentNamespacePermission.namespace_id == Namespace.id)
                & (AgentNamespacePermission.application_id == Namespace.application_id),
            )
            .where(
                AgentNamespacePermission.agent_id == agent.id,
                AgentNamespacePermission.application_id == agent.application_id,
                Namespace.application_id == agent.application_id,
            )
            .order_by(Namespace.created_at.desc(), Namespace.id.desc())
        )
    ).all()
    return [(row[0], row[1]) for row in rows]


async def get_owned_namespace(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    namespace_id: uuid.UUID,
) -> Namespace:
    """Fetch a namespace only if its parent application is owned by `owner_id`."""
    ns = await db.scalar(
        select(Namespace)
        .join(Application, Namespace.application_id == Application.id)
        .where(Namespace.id == namespace_id, Application.user_id == owner_id)
    )
    if ns is None:
        raise NamespaceNotFoundError("Namespace not found")
    return ns


async def update_namespace(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    namespace_id: uuid.UUID,
    name: str | None,
    slug: str | None,
    description: str | None,
    fields_set: set[str],
) -> Namespace:
    """Update an owned namespace's name, slug, or description."""
    ns = await get_owned_namespace(db, owner_id=owner_id, namespace_id=namespace_id)

    if "name" in fields_set and name is not None:
        ns.name = name
    if "slug" in fields_set and slug is not None:
        ns.slug = slug
    if "description" in fields_set:
        ns.description = description

    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise DuplicateNamespaceSlugError(
            "A namespace with this slug already exists in this application"
        ) from exc

    await db.refresh(ns)
    logger.info("Updated namespace_id=%s application_id=%s", ns.id, ns.application_id)
    return ns


async def delete_namespace(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    namespace_id: uuid.UUID,
) -> None:
    """Delete an owned namespace; PostgreSQL cascades clean up permissions and memories."""
    ns = await get_owned_namespace(db, owner_id=owner_id, namespace_id=namespace_id)
    await db.delete(ns)
    await db.commit()
    logger.info("Deleted namespace_id=%s application_id=%s", namespace_id, ns.application_id)
