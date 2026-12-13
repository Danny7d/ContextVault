import uuid
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request, status

from app.api.dependencies import (
    CurrentAgent,
    CurrentSubjectScope,
    DbSession,
    get_request_embedding_provider,
    get_request_settings,
)
from app.schemas.memory import MemoryListResponse, MemorySearchRequest
from app.schemas.session import MAX_BRIEFING_MEMORY_LIMIT, SessionBriefingResponse
from app.services.embedding_service import EmbeddingError, EmbeddingTimeoutError
from app.services.memory_service import (
    InvalidMemoryInputError,
    MemoryNamespaceNotFoundError,
    MemoryPermissionDeniedError,
    list_memories_for_agent,
)
from app.services.project_service import (
    ProjectNotFoundError,
    ProjectPermissionDeniedError,
    get_project_by_ref_for_agent,
    get_project_context_for_agent,
)
from app.services.retrieval_service import (
    MemorySearchStorageError,
    search_memories_for_agent,
)

router = APIRouter(prefix="/session", tags=["session"])


@router.get(
    "/briefing",
    response_model=SessionBriefingResponse,
    status_code=status.HTTP_200_OK,
)
async def get_session_briefing(
    request: Request,
    agent_ctx: CurrentAgent,
    subject_scope: CurrentSubjectScope,
    db: DbSession,
    project_ref: Annotated[str | None, Query(max_length=512)] = None,
    q: Annotated[str | None, Query(max_length=2000)] = None,
    memory_limit: Annotated[int, Query(ge=1, le=MAX_BRIEFING_MEMORY_LIMIT)] = 5,
) -> SessionBriefingResponse:
    """One-call session start for agents and CLI tooling.

    Resolves a project by id, external_ref, slug, or name and returns its
    structured context plus recent (or query-ranked) memories from its
    namespace — or across all readable namespaces when no project is given.
    """
    project_context = None
    namespace_id: uuid.UUID | None = None
    if project_ref is not None:
        try:
            project = await get_project_by_ref_for_agent(
                db, agent=agent_ctx.agent, project_ref=project_ref.strip()
            )
            project_context = await get_project_context_for_agent(
                db,
                agent=agent_ctx.agent,
                project_id=project.id,
                recent_events_limit=10,
            )
            namespace_id = project.namespace_id
        except ProjectNotFoundError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Project not found"
            ) from exc
        except ProjectPermissionDeniedError as exc:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)
            ) from exc

    try:
        if q is not None and q.strip():
            settings = get_request_settings(request)
            result = await search_memories_for_agent(
                db,
                settings=settings,
                embedding_provider=get_request_embedding_provider(request),
                agent=agent_ctx.agent,
                payload=MemorySearchRequest(
                    query=q.strip(),
                    namespace_id=namespace_id,
                    limit=memory_limit,
                    offset=0,
                ),
                subject_scope=subject_scope,
            )
            memories = result
        else:
            items, total = await list_memories_for_agent(
                db,
                agent=agent_ctx.agent,
                namespace_id=namespace_id,
                subject_id=None,
                tags=None,
                created_after=None,
                created_before=None,
                expires_before=None,
                limit=memory_limit,
                offset=0,
                subject_scope=subject_scope,
            )
            memories = MemoryListResponse(
                items=items,
                total=total,
                limit=memory_limit,
                offset=0,
                has_more=len(items) < total,
            )
    except InvalidMemoryInputError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    except (MemoryNamespaceNotFoundError, MemoryPermissionDeniedError) as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Memory operation is not authorized"
        ) from exc
    except EmbeddingTimeoutError as exc:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="Embedding generation timed out",
        ) from exc
    except (EmbeddingError, MemorySearchStorageError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Memory search temporarily unavailable",
        ) from exc

    return SessionBriefingResponse(
        project=project_context,
        memories=memories,
        memory_limit=memory_limit,
    )
