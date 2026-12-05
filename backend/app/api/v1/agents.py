import uuid

from fastapi import APIRouter, HTTPException, Response, status

from app.api.dependencies import CsrfAuth, CurrentAgent, CurrentAuth, DbSession
from app.models.agent import AgentNamespacePermission
from app.schemas.agent import (
    AgentCreateRequest,
    AgentListResponse,
    AgentMeResponse,
    AgentNamespacePermissionListResponse,
    AgentNamespacePermissionResponse,
    AgentResponse,
    AgentUpdateRequest,
    PermissionUpsertRequest,
)
from app.services.agent_service import (
    AgentNotFoundError,
    CrossApplicationPermissionError,
    DuplicateAgentNameError,
    PermissionNotFoundError,
    create_agent,
    delete_agent,
    delete_agent_namespace_permission,
    get_owned_agent,
    list_agent_permissions,
    list_agents,
    list_permissions_for_agent,
    update_agent,
    upsert_agent_namespace_permission,
)
from app.services.application_service import ApplicationNotFoundError
from app.services.namespace_service import NamespaceNotFoundError

app_agents_router = APIRouter(
    prefix="/apps/{application_id}/agents",
    tags=["agents"],
)
router = APIRouter(prefix="/agents", tags=["agents"])


def _to_permission_response(
    perm: AgentNamespacePermission,
) -> AgentNamespacePermissionResponse:
    ns = perm.namespace
    return AgentNamespacePermissionResponse(
        id=perm.id,
        application_id=perm.application_id,
        agent_id=perm.agent_id,
        namespace_id=perm.namespace_id,
        namespace_name=ns.name if ns is not None else None,
        namespace_slug=ns.slug if ns is not None else None,
        can_read=perm.can_read,
        can_write=perm.can_write,
        can_delete=perm.can_delete,
        created_at=perm.created_at,
        updated_at=perm.updated_at,
    )


@app_agents_router.post(
    "",
    response_model=AgentResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_app_agent(
    application_id: uuid.UUID,
    payload: AgentCreateRequest,
    auth: CsrfAuth,
    db: DbSession,
) -> AgentResponse:
    """Create a machine agent inside an application owned by the authenticated user."""
    try:
        agent = await create_agent(
            db,
            owner_id=auth.user.id,
            application_id=application_id,
            name=payload.name,
            description=payload.description,
            is_active=payload.is_active,
        )
    except ApplicationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found",
        ) from exc
    except DuplicateAgentNameError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An agent with this name already exists in this application",
        ) from exc

    return AgentResponse.model_validate(agent)


@app_agents_router.get(
    "",
    response_model=AgentListResponse,
    status_code=status.HTTP_200_OK,
)
async def list_app_agents(
    application_id: uuid.UUID,
    auth: CurrentAuth,
    db: DbSession,
) -> AgentListResponse:
    """List agents belonging to an application owned by the authenticated user."""
    try:
        agents = await list_agents(
            db,
            owner_id=auth.user.id,
            application_id=application_id,
        )
    except ApplicationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found",
        ) from exc

    return AgentListResponse(
        items=[AgentResponse.model_validate(item) for item in agents],
        total=len(agents),
    )


@router.get("/me", response_model=AgentMeResponse, status_code=status.HTTP_200_OK)
async def get_current_machine_agent(
    agent_ctx: CurrentAgent,
    db: DbSession,
) -> AgentMeResponse:
    """Return the Bearer-authenticated machine agent identity and explicit permissions."""
    permissions = await list_permissions_for_agent(db, agent_id=agent_ctx.agent.id)
    return AgentMeResponse(
        agent_id=agent_ctx.agent.id,
        application_id=agent_ctx.application.id,
        agent_name=agent_ctx.agent.name,
        api_key_id=agent_ctx.api_key.id,
        key_prefix=agent_ctx.api_key.key_prefix,
        permissions=[_to_permission_response(perm) for perm in permissions],
    )


@router.get(
    "/{agent_id}",
    response_model=AgentResponse,
    status_code=status.HTTP_200_OK,
)
async def get_agent(
    agent_id: uuid.UUID,
    auth: CurrentAuth,
    db: DbSession,
) -> AgentResponse:
    """Retrieve a single agent owned by the authenticated user."""
    try:
        agent = await get_owned_agent(db, owner_id=auth.user.id, agent_id=agent_id)
    except AgentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Agent not found",
        ) from exc

    return AgentResponse.model_validate(agent)


@router.patch(
    "/{agent_id}",
    response_model=AgentResponse,
    status_code=status.HTTP_200_OK,
)
async def patch_agent(
    agent_id: uuid.UUID,
    payload: AgentUpdateRequest,
    auth: CsrfAuth,
    db: DbSession,
) -> AgentResponse:
    """Update an owned agent's name, description, or active status."""
    try:
        agent = await update_agent(
            db,
            owner_id=auth.user.id,
            agent_id=agent_id,
            name=payload.name,
            description=payload.description,
            is_active=payload.is_active,
            fields_set=payload.model_fields_set,
        )
    except AgentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Agent not found",
        ) from exc
    except DuplicateAgentNameError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An agent with this name already exists in this application",
        ) from exc

    return AgentResponse.model_validate(agent)


@router.delete("/{agent_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_agent(
    agent_id: uuid.UUID,
    auth: CsrfAuth,
    db: DbSession,
) -> Response:
    """Delete an owned agent following existing cascading and SET NULL foreign keys."""
    try:
        await delete_agent(db, owner_id=auth.user.id, agent_id=agent_id)
    except AgentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Agent not found",
        ) from exc

    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put(
    "/{agent_id}/namespaces/{namespace_id}/permissions",
    response_model=AgentNamespacePermissionResponse,
    status_code=status.HTTP_200_OK,
)
async def put_agent_namespace_permission(
    agent_id: uuid.UUID,
    namespace_id: uuid.UUID,
    payload: PermissionUpsertRequest,
    auth: CsrfAuth,
    db: DbSession,
) -> AgentNamespacePermissionResponse:
    """Explicitly set read/write/delete permissions for an agent on a same-app namespace."""
    try:
        perm = await upsert_agent_namespace_permission(
            db,
            owner_id=auth.user.id,
            agent_id=agent_id,
            namespace_id=namespace_id,
            can_read=payload.can_read,
            can_write=payload.can_write,
            can_delete=payload.can_delete,
        )
    except AgentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Agent not found",
        ) from exc
    except NamespaceNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Namespace not found",
        ) from exc
    except CrossApplicationPermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    return _to_permission_response(perm)


@router.get(
    "/{agent_id}/namespaces",
    response_model=AgentNamespacePermissionListResponse,
    status_code=status.HTTP_200_OK,
)
async def get_agent_namespace_permissions(
    agent_id: uuid.UUID,
    auth: CurrentAuth,
    db: DbSession,
) -> AgentNamespacePermissionListResponse:
    """List explicit namespace permissions assigned to an owned agent."""
    try:
        perms = await list_agent_permissions(db, owner_id=auth.user.id, agent_id=agent_id)
    except AgentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Agent not found",
        ) from exc

    return AgentNamespacePermissionListResponse(
        items=[_to_permission_response(perm) for perm in perms],
        total=len(perms),
    )


@router.delete(
    "/{agent_id}/namespaces/{namespace_id}/permissions",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def remove_agent_namespace_permission(
    agent_id: uuid.UUID,
    namespace_id: uuid.UUID,
    auth: CsrfAuth,
    db: DbSession,
) -> Response:
    """Revoke an agent's explicit permission on a namespace."""
    try:
        await delete_agent_namespace_permission(
            db,
            owner_id=auth.user.id,
            agent_id=agent_id,
            namespace_id=namespace_id,
        )
    except AgentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Agent not found",
        ) from exc
    except NamespaceNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Namespace not found",
        ) from exc
    except CrossApplicationPermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except PermissionNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Permission not found",
        ) from exc

    return Response(status_code=status.HTTP_204_NO_CONTENT)
