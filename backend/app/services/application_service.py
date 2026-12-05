import logging
import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import slugify_name
from app.models.user import Application

logger = logging.getLogger(__name__)


class ApplicationNotFoundError(Exception):
    """Raised when an application does not exist or is not owned by the user."""


class DuplicateApplicationSlugError(Exception):
    """Raised when a user creates or renames an application to an existing slug."""


class InvalidApplicationSlugError(Exception):
    """Raised when an application name cannot produce a valid non-empty slug."""


async def create_application(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    name: str,
    slug: str | None,
) -> Application:
    """Create a new application owned exclusively by `owner_id`."""
    resolved_slug = slug if slug is not None else slugify_name(name)
    if not resolved_slug:
        raise InvalidApplicationSlugError(
            "Unable to derive a valid slug from name; please provide an explicit slug"
        )

    app_record = Application(
        user_id=owner_id,
        name=name.strip(),
        slug=resolved_slug,
    )
    db.add(app_record)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise DuplicateApplicationSlugError("An application with this slug already exists") from exc

    await db.refresh(app_record)
    logger.info("Created application_id=%s owner_id=%s", app_record.id, owner_id)
    return app_record


async def list_applications(db: AsyncSession, *, owner_id: uuid.UUID) -> list[Application]:
    """List applications owned by `owner_id`."""
    result = await db.scalars(
        select(Application)
        .where(Application.user_id == owner_id)
        .order_by(Application.created_at.desc(), Application.id.desc())
    )
    return list(result.all())


async def get_owned_application(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    application_id: uuid.UUID,
) -> Application:
    """Fetch an application only if owned by `owner_id`, returning generic not-found otherwise."""
    app_record = await db.scalar(
        select(Application).where(
            Application.id == application_id,
            Application.user_id == owner_id,
        )
    )
    if app_record is None:
        raise ApplicationNotFoundError("Application not found")
    return app_record


async def update_application(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    application_id: uuid.UUID,
    name: str | None,
    slug: str | None,
    fields_set: set[str],
) -> Application:
    """Update an owned application's name and/or slug."""
    app_record = await get_owned_application(db, owner_id=owner_id, application_id=application_id)

    if "name" in fields_set and name is not None:
        app_record.name = name
    if "slug" in fields_set and slug is not None:
        app_record.slug = slug

    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise DuplicateApplicationSlugError("An application with this slug already exists") from exc

    await db.refresh(app_record)
    logger.info("Updated application_id=%s owner_id=%s", app_record.id, owner_id)
    return app_record


async def delete_application(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    application_id: uuid.UUID,
) -> None:
    """Delete an owned application; database cascades clean up child records."""
    app_record = await get_owned_application(db, owner_id=owner_id, application_id=application_id)
    await db.delete(app_record)
    await db.commit()
    logger.info("Deleted application_id=%s owner_id=%s", application_id, owner_id)
