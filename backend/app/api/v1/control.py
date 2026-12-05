import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request, status

from app.api.dependencies import (
    CurrentAuth,
    DbSession,
    get_request_embedding_provider,
    get_request_settings,
)
from app.schemas.control import (
    ControlMemoryListResponse,
    ControlMemorySearchRequest,
    DashboardSummaryResponse,
    MemoryBrowseStatus,
    UsageLogListResponse,
    UsageSummaryResponse,
)
from app.schemas.memory import MemorySearchResponse
from app.services.agent_service import AgentNotFoundError
from app.services.application_service import ApplicationNotFoundError
from app.services.control_plane_service import (
    InvalidUsageStatusFilterError,
    get_dashboard_summary,
    get_usage_summary,
    list_control_memories,
    list_usage_logs,
    search_control_memories,
)
from app.services.embedding_service import (
    EmbeddingError,
    EmbeddingTimeoutError,
)
from app.services.memory_service import MemoryNamespaceNotFoundError
from app.services.namespace_service import NamespaceNotFoundError
from app.services.retrieval_service import MemorySearchStorageError

router = APIRouter(prefix="/control", tags=["control-plane"])


def _normalize_query_datetime(value: datetime | None, *, field_name: str) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"{field_name} must be timezone-aware (include a UTC offset or 'Z')",
        )
    return value.astimezone(UTC)


def _normalize_query_tags(raw_tags: list[str] | None) -> list[str] | None:
    if not raw_tags:
        return None
    cleaned: list[str] = []
    for item in raw_tags:
        for part in item.split(","):
            stripped = part.strip()
            if stripped and stripped not in cleaned:
                cleaned.append(stripped)
    return cleaned or None


def _raise_embedding_http_error(exc: EmbeddingError) -> None:
    if isinstance(exc, EmbeddingTimeoutError):
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="Embedding generation timed out",
        ) from exc
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Embedding provider unavailable",
    ) from exc


def _map_scope_errors(exc: Exception) -> HTTPException:
    if isinstance(exc, ApplicationNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Application not found")
    if isinstance(exc, NamespaceNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Namespace not found")
    if isinstance(exc, MemoryNamespaceNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Namespace not found")
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="Unexpected control-plane error",
    )


@router.get("/dashboard", response_model=DashboardSummaryResponse, status_code=status.HTTP_200_OK)
async def get_control_dashboard(
    auth: CurrentAuth,
    db: DbSession,
) -> DashboardSummaryResponse:
    """Return aggregate dashboard metrics scoped to the authenticated owner's applications."""
    return await get_dashboard_summary(db, owner_id=auth.user.id)


@router.get("/memories", response_model=ControlMemoryListResponse, status_code=status.HTTP_200_OK)
async def browse_control_memories(
    auth: CurrentAuth,
    db: DbSession,
    application_id: uuid.UUID | None = None,
    namespace_id: uuid.UUID | None = None,
    subject_id: Annotated[str | None, Query(min_length=1, max_length=255)] = None,
    tags: Annotated[list[str] | None, Query()] = None,
    status_filter: Annotated[MemoryBrowseStatus, Query(alias="status")] = "all",
    created_after: datetime | None = None,
    created_before: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ControlMemoryListResponse:
    """Browse memories across applications owned by the authenticated user."""
    norm_created_after = _normalize_query_datetime(created_after, field_name="created_after")
    norm_created_before = _normalize_query_datetime(created_before, field_name="created_before")
    norm_tags = _normalize_query_tags(tags)
    cleaned_subject = subject_id.strip() if subject_id is not None else None
    if subject_id is not None and not cleaned_subject:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="subject_id filter cannot be blank",
        )

    try:
        items, total = await list_control_memories(
            db,
            owner_id=auth.user.id,
            application_id=application_id,
            namespace_id=namespace_id,
            subject_id=cleaned_subject,
            tags=norm_tags,
            status=status_filter,
            created_after=norm_created_after,
            created_before=norm_created_before,
            limit=limit,
            offset=offset,
        )
    except (ApplicationNotFoundError, NamespaceNotFoundError, MemoryNamespaceNotFoundError) as exc:
        raise _map_scope_errors(exc) from exc

    return ControlMemoryListResponse(
        items=items,
        total=total,
        limit=limit,
        offset=offset,
        has_more=(offset + len(items)) < total,
    )


@router.post(
    "/memories/search",
    response_model=MemorySearchResponse,
    status_code=status.HTTP_200_OK,
)
async def search_control_memories_endpoint(
    payload: ControlMemorySearchRequest,
    request: Request,
    auth: CurrentAuth,
    db: DbSession,
) -> MemorySearchResponse:
    """Hybrid pgvector + FTS search restricted to the owner's applications."""
    settings = get_request_settings(request)
    embedding_provider = get_request_embedding_provider(request)

    try:
        return await search_control_memories(
            db,
            settings=settings,
            embedding_provider=embedding_provider,
            owner_id=auth.user.id,
            payload=payload,
        )
    except (ApplicationNotFoundError, NamespaceNotFoundError, MemoryNamespaceNotFoundError) as exc:
        raise _map_scope_errors(exc) from exc
    except EmbeddingError as exc:
        _raise_embedding_http_error(exc)
    except MemorySearchStorageError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Memory search temporarily unavailable",
        ) from exc


@router.get("/usage", response_model=UsageLogListResponse, status_code=status.HTTP_200_OK)
async def list_control_usage(
    auth: CurrentAuth,
    db: DbSession,
    application_id: uuid.UUID | None = None,
    agent_id: uuid.UUID | None = None,
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    created_after: datetime | None = None,
    created_before: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> UsageLogListResponse:
    """List machine API usage logs scoped to the authenticated user's applications."""
    norm_created_after = _normalize_query_datetime(created_after, field_name="created_after")
    norm_created_before = _normalize_query_datetime(created_before, field_name="created_before")

    try:
        items, total = await list_usage_logs(
            db,
            owner_id=auth.user.id,
            application_id=application_id,
            agent_id=agent_id,
            status=status_filter,
            created_after=norm_created_after,
            created_before=norm_created_before,
            limit=limit,
            offset=offset,
        )
    except ApplicationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found",
        ) from exc
    except AgentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Agent not found",
        ) from exc
    except InvalidUsageStatusFilterError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc

    return UsageLogListResponse(
        items=items,
        total=total,
        limit=limit,
        offset=offset,
        has_more=(offset + len(items)) < total,
    )


@router.get(
    "/usage/summary",
    response_model=UsageSummaryResponse,
    status_code=status.HTTP_200_OK,
)
async def get_control_usage_summary(
    auth: CurrentAuth,
    db: DbSession,
    application_id: uuid.UUID | None = None,
    agent_id: uuid.UUID | None = None,
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    created_after: datetime | None = None,
    created_before: datetime | None = None,
) -> UsageSummaryResponse:
    """Return aggregated request volume, error count, and average latency."""
    norm_created_after = _normalize_query_datetime(created_after, field_name="created_after")
    norm_created_before = _normalize_query_datetime(created_before, field_name="created_before")

    try:
        return await get_usage_summary(
            db,
            owner_id=auth.user.id,
            application_id=application_id,
            agent_id=agent_id,
            status=status_filter,
            created_after=norm_created_after,
            created_before=norm_created_before,
        )
    except ApplicationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found",
        ) from exc
    except AgentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Agent not found",
        ) from exc
    except InvalidUsageStatusFilterError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
