import uuid
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status

from app.api.dependencies import CsrfAuth, CurrentAgent, CurrentAuth, DbSession
from app.schemas.project import (
    PROJECT_EVENT_TYPES,
    EnsureProjectResponse,
    ProjectContextResponse,
    ProjectCreateRequest,
    ProjectEventCreateRequest,
    ProjectEventListResponse,
    ProjectEventResponse,
    ProjectListResponse,
    ProjectResponse,
    ProjectStateResponse,
    ProjectStateUpdateRequest,
    ProjectUpdateRequest,
)
from app.services.application_service import ApplicationNotFoundError, get_owned_application
from app.services.project_service import (
    ProjectConflictError,
    ProjectNotFoundError,
    ProjectPermissionDeniedError,
    ProjectStateConflictError,
    append_event_for_agent,
    create_project_for_agent,
    create_project_for_owner,
    ensure_project_for_agent,
    get_project_context_for_agent,
    get_project_for_agent,
    get_state_for_agent,
    list_events_for_agent,
    list_projects_for_agent,
    list_projects_for_application,
    update_project_for_agent,
    update_state_for_agent,
)

router = APIRouter(prefix="/projects", tags=["projects"])
app_projects_router = APIRouter(
    prefix="/apps/{application_id}/projects",
    tags=["projects"],
)


def _raise_project_http_error(exc: Exception) -> None:
    if isinstance(exc, ProjectNotFoundError):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    if isinstance(exc, ProjectPermissionDeniedError):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    if isinstance(exc, (ProjectConflictError, ProjectStateConflictError)):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    raise exc


@router.post(
    "",
    response_model=ProjectResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_project(
    payload: ProjectCreateRequest,
    agent_ctx: CurrentAgent,
    db: DbSession,
) -> ProjectResponse:
    """Create a project with its dedicated namespace, initial state, and event atomically."""
    try:
        return await create_project_for_agent(db, agent=agent_ctx.agent, payload=payload)
    except (ProjectConflictError, ProjectPermissionDeniedError) as exc:
        _raise_project_http_error(exc)


@router.post(
    "/ensure",
    response_model=EnsureProjectResponse,
    status_code=status.HTTP_200_OK,
)
async def ensure_project(
    payload: ProjectCreateRequest,
    agent_ctx: CurrentAgent,
    db: DbSession,
) -> EnsureProjectResponse:
    """Get-or-create a project resolved by external_ref, then slug, then name.

    Agents call this with a stable ref (e.g. a git remote URL) so every agent
    converges on the same project without out-of-band coordination.
    """
    try:
        return await ensure_project_for_agent(db, agent=agent_ctx.agent, payload=payload)
    except (ProjectConflictError, ProjectPermissionDeniedError) as exc:
        _raise_project_http_error(exc)


@router.get(
    "",
    response_model=ProjectListResponse,
    status_code=status.HTTP_200_OK,
)
async def list_projects(
    agent_ctx: CurrentAgent,
    db: DbSession,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ProjectListResponse:
    """List projects whose dedicated namespaces the agent can read."""
    try:
        items, total = await list_projects_for_agent(
            db, agent=agent_ctx.agent, limit=limit, offset=offset
        )
    except ProjectPermissionDeniedError as exc:
        _raise_project_http_error(exc)

    return ProjectListResponse(
        items=items,
        total=total,
        limit=limit,
        offset=offset,
        has_more=(offset + len(items)) < total,
    )


@router.get(
    "/{project_id}",
    response_model=ProjectResponse,
    status_code=status.HTTP_200_OK,
)
async def get_project(
    project_id: uuid.UUID,
    agent_ctx: CurrentAgent,
    db: DbSession,
) -> ProjectResponse:
    """Retrieve a single project authorized by read permission on its namespace."""
    try:
        return await get_project_for_agent(db, agent=agent_ctx.agent, project_id=project_id)
    except (ProjectNotFoundError, ProjectPermissionDeniedError) as exc:
        _raise_project_http_error(exc)


@router.patch(
    "/{project_id}",
    response_model=ProjectResponse,
    status_code=status.HTTP_200_OK,
)
async def patch_project(
    project_id: uuid.UUID,
    payload: ProjectUpdateRequest,
    agent_ctx: CurrentAgent,
    db: DbSession,
) -> ProjectResponse:
    """Update project name, description, or status (`can_write` required)."""
    try:
        return await update_project_for_agent(
            db, agent=agent_ctx.agent, project_id=project_id, payload=payload
        )
    except (ProjectNotFoundError, ProjectPermissionDeniedError, ProjectConflictError) as exc:
        _raise_project_http_error(exc)


@router.get(
    "/{project_id}/state",
    response_model=ProjectStateResponse,
    status_code=status.HTTP_200_OK,
)
async def get_project_state(
    project_id: uuid.UUID,
    agent_ctx: CurrentAgent,
    db: DbSession,
) -> ProjectStateResponse:
    """Return the current structured project state (`can_read` required)."""
    try:
        return await get_state_for_agent(db, agent=agent_ctx.agent, project_id=project_id)
    except (ProjectNotFoundError, ProjectPermissionDeniedError) as exc:
        _raise_project_http_error(exc)


@router.put(
    "/{project_id}/state",
    response_model=ProjectStateResponse,
    status_code=status.HTTP_200_OK,
)
async def put_project_state(
    project_id: uuid.UUID,
    payload: ProjectStateUpdateRequest,
    agent_ctx: CurrentAgent,
    db: DbSession,
) -> ProjectStateResponse:
    """Replace project state; `expected_version` must match or returns 409."""
    try:
        return await update_state_for_agent(
            db, agent=agent_ctx.agent, project_id=project_id, payload=payload
        )
    except (
        ProjectNotFoundError,
        ProjectPermissionDeniedError,
        ProjectStateConflictError,
    ) as exc:
        _raise_project_http_error(exc)


@router.get(
    "/{project_id}/events",
    response_model=ProjectEventListResponse,
    status_code=status.HTTP_200_OK,
)
async def list_project_events(
    project_id: uuid.UUID,
    agent_ctx: CurrentAgent,
    db: DbSession,
    event_type: PROJECT_EVENT_TYPES | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ProjectEventListResponse:
    """Page through the append-only project event history (`can_read` required)."""
    try:
        items, total = await list_events_for_agent(
            db,
            agent=agent_ctx.agent,
            project_id=project_id,
            event_type=event_type,
            limit=limit,
            offset=offset,
        )
    except (ProjectNotFoundError, ProjectPermissionDeniedError) as exc:
        _raise_project_http_error(exc)

    return ProjectEventListResponse(
        items=items,
        total=total,
        limit=limit,
        offset=offset,
        has_more=(offset + len(items)) < total,
    )


@router.post(
    "/{project_id}/events",
    response_model=ProjectEventResponse,
    status_code=status.HTTP_201_CREATED,
)
async def append_project_event(
    project_id: uuid.UUID,
    payload: ProjectEventCreateRequest,
    agent_ctx: CurrentAgent,
    db: DbSession,
) -> ProjectEventResponse:
    """Append an agent-authored event (decision, task, blocker, etc.) to the history."""
    try:
        return await append_event_for_agent(
            db, agent=agent_ctx.agent, project_id=project_id, payload=payload
        )
    except (ProjectNotFoundError, ProjectPermissionDeniedError) as exc:
        _raise_project_http_error(exc)


@app_projects_router.get(
    "",
    response_model=ProjectListResponse,
    status_code=status.HTTP_200_OK,
)
async def list_app_projects(
    application_id: uuid.UUID,
    auth: CurrentAuth,
    db: DbSession,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ProjectListResponse:
    """List all projects in an application owned by the authenticated user."""
    try:
        await get_owned_application(db, owner_id=auth.user.id, application_id=application_id)
    except ApplicationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found",
        ) from exc

    items, total = await list_projects_for_application(
        db, application_id=application_id, limit=limit, offset=offset
    )
    return ProjectListResponse(
        items=items,
        total=total,
        limit=limit,
        offset=offset,
        has_more=(offset + len(items)) < total,
    )


@app_projects_router.post(
    "",
    response_model=ProjectResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_app_project(
    application_id: uuid.UUID,
    payload: ProjectCreateRequest,
    auth: CsrfAuth,
    db: DbSession,
) -> ProjectResponse:
    """Create a project (with its dedicated namespace) inside an owned application.

    No agent is granted access automatically; assign namespace permissions to agents
    afterwards through the existing agent permission endpoints.
    """
    try:
        await get_owned_application(db, owner_id=auth.user.id, application_id=application_id)
    except ApplicationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found",
        ) from exc

    try:
        return await create_project_for_owner(db, application_id=application_id, payload=payload)
    except ProjectConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc


@router.get(
    "/{project_id}/context",
    response_model=ProjectContextResponse,
    status_code=status.HTTP_200_OK,
)
async def get_project_context(
    project_id: uuid.UUID,
    agent_ctx: CurrentAgent,
    db: DbSession,
    events_limit: Annotated[int, Query(ge=1, le=50)] = 10,
) -> ProjectContextResponse:
    """Compact context for a new agent task: state + only the most recent events."""
    try:
        return await get_project_context_for_agent(
            db,
            agent=agent_ctx.agent,
            project_id=project_id,
            recent_events_limit=events_limit,
        )
    except (ProjectNotFoundError, ProjectPermissionDeniedError) as exc:
        _raise_project_http_error(exc)
