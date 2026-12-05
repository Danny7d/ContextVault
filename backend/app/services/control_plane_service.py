import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import ColumnElement, Select, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.models.agent import Agent, ApiKey, Namespace
from app.models.memory import ApiUsageLog, Memory
from app.models.user import Application
from app.schemas.control import (
    ControlMemoryItem,
    ControlMemorySearchRequest,
    DashboardActivityItem,
    DashboardSummaryResponse,
    MemoryBrowseStatus,
    UsageLogItemResponse,
    UsageSummaryResponse,
)
from app.schemas.memory import MemorySearchResponse
from app.services.agent_service import get_owned_agent
from app.services.application_service import get_owned_application
from app.services.embedding_service import EmbeddingProvider
from app.services.namespace_service import NamespaceNotFoundError, get_owned_namespace
from app.services.retrieval_service import execute_hybrid_search

RECENT_ACTIVITY_LIMIT = 10


class InvalidUsageStatusFilterError(Exception):
    """Raised when the usage `status` filter cannot be parsed."""


def _parse_status_filter(raw: str | None) -> ColumnElement[bool] | None:
    """Translate a user-facing status filter into a SQLAlchemy predicate."""
    if raw is None or not raw.strip():
        return None
    cleaned = raw.strip().lower()
    if cleaned.isdigit():
        code = int(cleaned)
        if not 100 <= code <= 599:
            raise InvalidUsageStatusFilterError("status code must be between 100 and 599")
        return ApiUsageLog.status_code == code
    if cleaned in {"2xx", "3xx", "4xx", "5xx"}:
        prefix = int(cleaned[0]) * 100
        return and_(
            ApiUsageLog.status_code >= prefix,
            ApiUsageLog.status_code <= prefix + 99,
        )
    if cleaned == "error":
        return ApiUsageLog.status_code >= 400
    raise InvalidUsageStatusFilterError(
        "status must be an HTTP status code, a class like '4xx', or 'error'"
    )


def _owned_app_ids_select(owner_id: uuid.UUID) -> Select[tuple[uuid.UUID]]:
    """Subquery selecting every application id owned by `owner_id`."""
    return select(Application.id).where(Application.user_id == owner_id)


async def _owned_app_ids(db: AsyncSession, owner_id: uuid.UUID) -> list[uuid.UUID]:
    return list((await db.scalars(_owned_app_ids_select(owner_id))).all())


async def get_dashboard_summary(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
) -> DashboardSummaryResponse:
    """Compute dashboard metrics with aggregate queries scoped to owned applications."""
    app_ids = _owned_app_ids_select(owner_id)
    cutoff_24h = datetime.now(UTC) - timedelta(hours=24)

    applications = int(
        await db.scalar(select(func.count(Application.id)).where(Application.user_id == owner_id))
        or 0
    )
    namespaces = int(
        await db.scalar(
            select(func.count(Namespace.id)).where(Namespace.application_id.in_(app_ids))
        )
        or 0
    )
    agents = int(
        await db.scalar(select(func.count(Agent.id)).where(Agent.application_id.in_(app_ids))) or 0
    )
    active_agents = int(
        await db.scalar(
            select(func.count(Agent.id)).where(
                Agent.application_id.in_(app_ids),
                Agent.is_active.is_(True),
            )
        )
        or 0
    )
    memories = int(
        await db.scalar(select(func.count(Memory.id)).where(Memory.application_id.in_(app_ids)))
        or 0
    )
    api_keys = int(
        await db.scalar(select(func.count(ApiKey.id)).where(ApiKey.application_id.in_(app_ids)))
        or 0
    )

    recent_window = and_(
        ApiUsageLog.application_id.in_(app_ids),
        ApiUsageLog.created_at >= cutoff_24h,
    )
    requests_24h = int(
        await db.scalar(select(func.count(ApiUsageLog.id)).where(recent_window)) or 0
    )
    errors_24h = int(
        await db.scalar(
            select(func.count(ApiUsageLog.id)).where(recent_window, ApiUsageLog.status_code >= 400)
        )
        or 0
    )
    avg_latency = await db.scalar(select(func.avg(ApiUsageLog.latency_ms)).where(recent_window))

    activity_rows = (
        await db.execute(
            select(ApiUsageLog, Application.name, Agent.name)
            .join(Application, ApiUsageLog.application_id == Application.id)
            .outerjoin(Agent, ApiUsageLog.agent_id == Agent.id)
            .where(Application.user_id == owner_id)
            .order_by(ApiUsageLog.created_at.desc(), ApiUsageLog.id.desc())
            .limit(RECENT_ACTIVITY_LIMIT)
        )
    ).all()

    recent_activity = [
        DashboardActivityItem(
            id=log.id,
            created_at=log.created_at,
            application_id=log.application_id,
            application_name=app_name,
            agent_id=log.agent_id,
            agent_name=agent_name,
            method=log.method,
            path=log.path,
            status_code=log.status_code,
            latency_ms=log.latency_ms,
        )
        for log, app_name, agent_name in activity_rows
    ]

    return DashboardSummaryResponse(
        applications=applications,
        namespaces=namespaces,
        agents=agents,
        active_agents=active_agents,
        memories=memories,
        api_keys=api_keys,
        requests_24h=requests_24h,
        errors_24h=errors_24h,
        avg_latency_ms_24h=(round(float(avg_latency), 2) if avg_latency is not None else None),
        recent_activity=recent_activity,
    )


def _memory_status_predicate(
    status: MemoryBrowseStatus, *, now: datetime
) -> ColumnElement[bool] | None:
    if status == "all":
        return None
    if status == "archived":
        return Memory.archived_at.is_not(None)
    active_pred = and_(
        Memory.archived_at.is_(None),
        or_(Memory.expires_at.is_(None), Memory.expires_at > now),
    )
    if status == "active":
        return active_pred
    # expired: not archived and expires_at has passed
    return and_(
        Memory.archived_at.is_(None),
        Memory.expires_at.is_not(None),
        Memory.expires_at <= now,
    )


async def list_control_memories(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    application_id: uuid.UUID | None,
    namespace_id: uuid.UUID | None,
    subject_id: str | None,
    tags: list[str] | None,
    status: MemoryBrowseStatus,
    created_after: datetime | None,
    created_before: datetime | None,
    limit: int,
    offset: int,
) -> tuple[list[ControlMemoryItem], int]:
    """List memories across all applications owned by `owner_id` with filters."""
    if application_id is not None:
        # Raises ApplicationNotFoundError for foreign or missing applications.
        await get_owned_application(db, owner_id=owner_id, application_id=application_id)

    if namespace_id is not None:
        namespace = await get_owned_namespace(db, owner_id=owner_id, namespace_id=namespace_id)
        if application_id is not None and namespace.application_id != application_id:
            raise NamespaceNotFoundError("Namespace not found")

    now = datetime.now(UTC)
    predicates: list[ColumnElement[bool]] = [Application.user_id == owner_id]
    if application_id is not None:
        predicates.append(Memory.application_id == application_id)
    if namespace_id is not None:
        predicates.append(Memory.namespace_id == namespace_id)
    if subject_id is not None:
        predicates.append(Memory.subject_id == subject_id)
    if tags:
        predicates.append(Memory.tags.contains(tags))
    if created_after is not None:
        predicates.append(Memory.created_at >= created_after)
    if created_before is not None:
        predicates.append(Memory.created_at <= created_before)
    status_pred = _memory_status_predicate(status, now=now)
    if status_pred is not None:
        predicates.append(status_pred)

    base_select = (
        select(Memory, Namespace.name, Application.name)
        .join(
            Namespace,
            and_(
                Memory.namespace_id == Namespace.id,
                Memory.application_id == Namespace.application_id,
            ),
        )
        .join(Application, Memory.application_id == Application.id)
        .where(*predicates)
    )

    total = int(
        await db.scalar(
            select(func.count(Memory.id))
            .join(Application, Memory.application_id == Application.id)
            .where(*predicates)
        )
        or 0
    )

    rows = (
        await db.execute(
            base_select.order_by(Memory.created_at.desc(), Memory.id.desc())
            .limit(limit)
            .offset(offset)
        )
    ).all()

    items = [
        ControlMemoryItem(
            id=memory.id,
            application_id=memory.application_id,
            application_name=app_name,
            namespace_id=memory.namespace_id,
            namespace_name=ns_name,
            created_by_agent_id=memory.created_by_agent_id,
            subject_id=memory.subject_id,
            content=memory.content,
            metadata=dict(memory.metadata_ or {}),
            tags=list(memory.tags or []),
            importance_score=memory.importance_score,
            version=memory.version,
            expires_at=memory.expires_at,
            archived_at=memory.archived_at,
            is_expired=(
                memory.archived_at is None
                and memory.expires_at is not None
                and memory.expires_at <= now
            ),
            is_archived=memory.archived_at is not None,
            created_at=memory.created_at,
            updated_at=memory.updated_at,
        )
        for memory, ns_name, app_name in rows
    ]
    return items, total


async def search_control_memories(
    db: AsyncSession,
    *,
    settings: Settings,
    embedding_provider: EmbeddingProvider,
    owner_id: uuid.UUID,
    payload: ControlMemorySearchRequest,
) -> MemorySearchResponse:
    """Hybrid search restricted to namespaces inside applications owned by `owner_id`."""
    if payload.application_id is not None:
        await get_owned_application(db, owner_id=owner_id, application_id=payload.application_id)
        application_ids = [payload.application_id]
    else:
        application_ids = await _owned_app_ids(db, owner_id)

    if payload.namespace_id is not None:
        namespace = await get_owned_namespace(
            db, owner_id=owner_id, namespace_id=payload.namespace_id
        )
        if (
            payload.application_id is not None
            and namespace.application_id != payload.application_id
        ):
            raise NamespaceNotFoundError("Namespace not found")
        namespace_ids = [namespace.id]
    else:
        namespace_ids = list(
            (
                await db.scalars(
                    select(Namespace.id).where(Namespace.application_id.in_(application_ids))
                )
            ).all()
        )

    return await execute_hybrid_search(
        db,
        settings=settings,
        embedding_provider=embedding_provider,
        application_ids=application_ids,
        namespace_ids=namespace_ids,
        payload=payload,
        log_context=f"owner_id={owner_id}",
    )


def _usage_base_select(owner_id: uuid.UUID):
    """Base query joining usage logs to owned applications and (optional) agents."""
    return (
        select(ApiUsageLog, Application.name, Agent.name)
        .join(Application, ApiUsageLog.application_id == Application.id)
        .outerjoin(Agent, ApiUsageLog.agent_id == Agent.id)
        .where(Application.user_id == owner_id)
    )


def _apply_usage_filters(
    stmt,
    *,
    application_id: uuid.UUID | None,
    agent_id: uuid.UUID | None,
    status_filter: ColumnElement[bool] | None,
    created_after: datetime | None,
    created_before: datetime | None,
):
    predicates: list[ColumnElement[bool]] = []
    if application_id is not None:
        predicates.append(ApiUsageLog.application_id == application_id)
    if agent_id is not None:
        predicates.append(ApiUsageLog.agent_id == agent_id)
    if status_filter is not None:
        predicates.append(status_filter)
    if created_after is not None:
        predicates.append(ApiUsageLog.created_at >= created_after)
    if created_before is not None:
        predicates.append(ApiUsageLog.created_at <= created_before)
    if not predicates:
        return stmt
    return stmt.where(*predicates)


async def list_usage_logs(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    application_id: uuid.UUID | None,
    agent_id: uuid.UUID | None,
    status: str | None,
    created_after: datetime | None,
    created_before: datetime | None,
    limit: int,
    offset: int,
) -> tuple[list[UsageLogItemResponse], int]:
    """List machine API usage logs scoped to the owner's applications."""
    if application_id is not None:
        await get_owned_application(db, owner_id=owner_id, application_id=application_id)
    if agent_id is not None:
        await get_owned_agent(db, owner_id=owner_id, agent_id=agent_id)

    status_filter = _parse_status_filter(status)
    base = _usage_base_select(owner_id)

    count_stmt = _apply_usage_filters(
        select(func.count(ApiUsageLog.id))
        .join(Application, ApiUsageLog.application_id == Application.id)
        .where(Application.user_id == owner_id),
        application_id=application_id,
        agent_id=agent_id,
        status_filter=status_filter,
        created_after=created_after,
        created_before=created_before,
    )
    total = int(await db.scalar(count_stmt) or 0)

    rows_stmt = _apply_usage_filters(
        base,
        application_id=application_id,
        agent_id=agent_id,
        status_filter=status_filter,
        created_after=created_after,
        created_before=created_before,
    ).order_by(ApiUsageLog.created_at.desc(), ApiUsageLog.id.desc())

    rows = (await db.execute(rows_stmt.limit(limit).offset(offset))).all()

    items = [
        UsageLogItemResponse(
            id=log.id,
            created_at=log.created_at,
            application_id=log.application_id,
            application_name=app_name,
            agent_id=log.agent_id,
            agent_name=agent_name,
            method=log.method,
            path=log.path,
            status_code=log.status_code,
            latency_ms=log.latency_ms,
        )
        for log, app_name, agent_name in rows
    ]
    return items, total


async def get_usage_summary(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    application_id: uuid.UUID | None,
    agent_id: uuid.UUID | None,
    status: str | None,
    created_after: datetime | None,
    created_before: datetime | None,
) -> UsageSummaryResponse:
    """Compute request volume, error count, and average latency via aggregation."""
    if application_id is not None:
        await get_owned_application(db, owner_id=owner_id, application_id=application_id)
    if agent_id is not None:
        await get_owned_agent(db, owner_id=owner_id, agent_id=agent_id)

    status_filter = _parse_status_filter(status)
    stmt = _apply_usage_filters(
        select(
            func.count(ApiUsageLog.id),
            func.count(ApiUsageLog.id).filter(ApiUsageLog.status_code >= 400),
            func.avg(ApiUsageLog.latency_ms),
        )
        .join(Application, ApiUsageLog.application_id == Application.id)
        .where(Application.user_id == owner_id),
        application_id=application_id,
        agent_id=agent_id,
        status_filter=status_filter,
        created_after=created_after,
        created_before=created_before,
    )
    total, errors, avg_latency = (await db.execute(stmt)).one()
    return UsageSummaryResponse(
        total_requests=int(total or 0),
        error_count=int(errors or 0),
        avg_latency_ms=(round(float(avg_latency), 2) if avg_latency is not None else None),
    )
