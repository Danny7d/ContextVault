import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Query, Request, Response, status

from app.api.dependencies import (
    CurrentAgent,
    CurrentSubjectScope,
    DbSession,
    get_request_embedding_provider,
    get_request_settings,
)
from app.schemas.memory import (
    MemoryCreateRequest,
    MemoryListResponse,
    MemoryResponse,
    MemorySearchRequest,
    MemorySearchResponse,
    MemoryUpdateRequest,
)
from app.services.embedding_service import (
    EmbeddingError,
    EmbeddingTimeoutError,
)
from app.services.memory_service import (
    IdempotencyConflictError,
    InvalidMemoryInputError,
    MemoryNamespaceNotFoundError,
    MemoryNotFoundError,
    MemoryPermissionDeniedError,
    MemoryVersionConflictError,
    create_memory_for_agent,
    delete_memory_for_agent,
    get_memory_for_agent,
    list_memories_for_agent,
    update_memory_for_agent,
)
from app.services.retrieval_service import (
    MemorySearchStorageError,
    search_memories_for_agent,
)

router = APIRouter(prefix="/memories", tags=["memories"])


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


@router.post(
    "",
    response_model=MemoryResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_memory(
    payload: MemoryCreateRequest,
    request: Request,
    response: Response,
    agent_ctx: CurrentAgent,
    subject_scope: CurrentSubjectScope,
    db: DbSession,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> MemoryResponse:
    """Ingest a memory and synchronously generate its pgvector embedding."""
    settings = get_request_settings(request)
    embedding_provider = get_request_embedding_provider(request)
    session_factory = request.app.state.session_factory

    try:
        memory_resp, replayed = await create_memory_for_agent(
            db,
            session_factory=session_factory,
            settings=settings,
            embedding_provider=embedding_provider,
            agent=agent_ctx.agent,
            payload=payload,
            idempotency_key=idempotency_key,
            subject_scope=subject_scope,
        )
    except InvalidMemoryInputError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except MemoryNamespaceNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Namespace not found",
        ) from exc
    except MemoryPermissionDeniedError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except IdempotencyConflictError as exc:
        headers = {"Retry-After": "1"} if exc.in_progress else None
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
            headers=headers,
        ) from exc
    except EmbeddingError as exc:
        _raise_embedding_http_error(exc)

    if replayed:
        response.headers["X-Idempotency-Replayed"] = "true"
    return memory_resp


@router.get(
    "",
    response_model=MemoryListResponse,
    status_code=status.HTTP_200_OK,
)
async def list_memories(
    agent_ctx: CurrentAgent,
    subject_scope: CurrentSubjectScope,
    db: DbSession,
    namespace_id: uuid.UUID | None = None,
    subject_id: Annotated[str | None, Query(min_length=1, max_length=255)] = None,
    tags: Annotated[list[str] | None, Query()] = None,
    created_after: datetime | None = None,
    created_before: datetime | None = None,
    expires_before: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> MemoryListResponse:
    """List non-expired memories in namespaces readable by the authenticated agent."""
    norm_created_after = _normalize_query_datetime(created_after, field_name="created_after")
    norm_created_before = _normalize_query_datetime(created_before, field_name="created_before")
    norm_expires_before = _normalize_query_datetime(expires_before, field_name="expires_before")
    norm_tags = _normalize_query_tags(tags)
    cleaned_subject = subject_id.strip() if subject_id is not None else None
    if subject_id is not None and not cleaned_subject:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="subject_id filter cannot be blank",
        )

    try:
        items, total = await list_memories_for_agent(
            db,
            agent=agent_ctx.agent,
            namespace_id=namespace_id,
            subject_id=cleaned_subject,
            tags=norm_tags,
            created_after=norm_created_after,
            created_before=norm_created_before,
            expires_before=norm_expires_before,
            limit=limit,
            offset=offset,
            subject_scope=subject_scope,
        )
    except MemoryNamespaceNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Namespace not found",
        ) from exc
    except MemoryPermissionDeniedError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc

    return MemoryListResponse(
        items=items,
        total=total,
        limit=limit,
        offset=offset,
        has_more=(offset + len(items)) < total,
    )


@router.post(
    "/search",
    response_model=MemorySearchResponse,
    status_code=status.HTTP_200_OK,
)
async def search_memories(
    payload: MemorySearchRequest,
    request: Request,
    agent_ctx: CurrentAgent,
    subject_scope: CurrentSubjectScope,
    db: DbSession,
) -> MemorySearchResponse:
    """Hybrid pgvector + PostgreSQL full-text search combined via Reciprocal Rank Fusion."""
    settings = get_request_settings(request)
    embedding_provider = get_request_embedding_provider(request)

    try:
        return await search_memories_for_agent(
            db,
            settings=settings,
            embedding_provider=embedding_provider,
            agent=agent_ctx.agent,
            payload=payload,
            subject_scope=subject_scope,
        )
    except InvalidMemoryInputError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except MemoryNamespaceNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Namespace not found",
        ) from exc
    except MemoryPermissionDeniedError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except EmbeddingError as exc:
        _raise_embedding_http_error(exc)
    except MemorySearchStorageError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Memory search temporarily unavailable",
        ) from exc


@router.get(
    "/{memory_id}",
    response_model=MemoryResponse,
    status_code=status.HTTP_200_OK,
)
async def get_memory(
    memory_id: uuid.UUID,
    agent_ctx: CurrentAgent,
    subject_scope: CurrentSubjectScope,
    db: DbSession,
) -> MemoryResponse:
    """Retrieve a single non-expired memory authorized for the authenticated agent."""
    try:
        return await get_memory_for_agent(
            db,
            agent=agent_ctx.agent,
            memory_id=memory_id,
            subject_scope=subject_scope,
        )
    except MemoryNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Memory not found",
        ) from exc
    except MemoryPermissionDeniedError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc


@router.patch(
    "/{memory_id}",
    response_model=MemoryResponse,
    status_code=status.HTTP_200_OK,
)
async def patch_memory(
    memory_id: uuid.UUID,
    payload: MemoryUpdateRequest,
    request: Request,
    agent_ctx: CurrentAgent,
    subject_scope: CurrentSubjectScope,
    db: DbSession,
) -> MemoryResponse:
    """Update mutable memory fields, re-embedding only when content changes."""
    settings = get_request_settings(request)
    embedding_provider = get_request_embedding_provider(request)

    try:
        return await update_memory_for_agent(
            db,
            settings=settings,
            embedding_provider=embedding_provider,
            agent=agent_ctx.agent,
            memory_id=memory_id,
            payload=payload,
            subject_scope=subject_scope,
        )
    except InvalidMemoryInputError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except MemoryNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Memory not found",
        ) from exc
    except MemoryPermissionDeniedError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except MemoryVersionConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except EmbeddingError as exc:
        _raise_embedding_http_error(exc)


@router.delete(
    "/{memory_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_memory(
    memory_id: uuid.UUID,
    agent_ctx: CurrentAgent,
    subject_scope: CurrentSubjectScope,
    db: DbSession,
) -> Response:
    """Hard-delete a memory and cascade-remove its embeddings."""
    try:
        await delete_memory_for_agent(
            db,
            agent=agent_ctx.agent,
            memory_id=memory_id,
            subject_scope=subject_scope,
        )
    except MemoryNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Memory not found",
        ) from exc
    except MemoryPermissionDeniedError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc

    return Response(status_code=status.HTTP_204_NO_CONTENT)
