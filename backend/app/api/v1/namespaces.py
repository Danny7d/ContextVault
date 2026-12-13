import uuid

from fastapi import APIRouter, HTTPException, Response, status

from app.api.dependencies import (
    CsrfAuth,
    CurrentAgent,
    CurrentAuth,
    DbSession,
)
from app.schemas.namespace import (
    AgentNamespaceListResponse,
    AgentNamespaceResponse,
    NamespaceCreateRequest,
    NamespaceListResponse,
    NamespaceResponse,
    NamespaceUpdateRequest,
)
from app.services.application_service import ApplicationNotFoundError
from app.services.namespace_service import (
    DuplicateNamespaceSlugError,
    InvalidNamespaceSlugError,
    NamespaceNotFoundError,
    create_namespace,
    delete_namespace,
    get_owned_namespace,
    list_namespaces,
    list_namespaces_for_agent,
    update_namespace,
)

app_namespaces_router = APIRouter(
    prefix="/apps/{application_id}/namespaces",
    tags=["namespaces"],
)
router = APIRouter(prefix="/namespaces", tags=["namespaces"])


@router.get(
    "",
    response_model=AgentNamespaceListResponse,
    status_code=status.HTTP_200_OK,
)
async def list_agent_namespaces(
    agent_ctx: CurrentAgent,
    db: DbSession,
) -> AgentNamespaceListResponse:
    """List namespaces the authenticated agent holds any permission on.

    Machine-facing counterpart to the owner session endpoints: agents use this
    to discover namespace IDs for memory writes and subject-token minting.
    """
    rows = await list_namespaces_for_agent(db, agent=agent_ctx.agent)
    items = [
        AgentNamespaceResponse(
            **NamespaceResponse.model_validate(ns).model_dump(),
            can_read=perm.can_read,
            can_write=perm.can_write,
            can_delete=perm.can_delete,
        )
        for ns, perm in rows
    ]
    return AgentNamespaceListResponse(items=items, total=len(items))


@app_namespaces_router.post(
    "",
    response_model=NamespaceResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_app_namespace(
    application_id: uuid.UUID,
    payload: NamespaceCreateRequest,
    auth: CsrfAuth,
    db: DbSession,
) -> NamespaceResponse:
    """Create a namespace inside an application owned by the authenticated user."""
    try:
        ns = await create_namespace(
            db,
            owner_id=auth.user.id,
            application_id=application_id,
            name=payload.name,
            slug=payload.slug,
            description=payload.description,
        )
    except ApplicationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found",
        ) from exc
    except InvalidNamespaceSlugError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except DuplicateNamespaceSlugError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A namespace with this slug already exists in this application",
        ) from exc

    return NamespaceResponse.model_validate(ns)


@app_namespaces_router.get(
    "",
    response_model=NamespaceListResponse,
    status_code=status.HTTP_200_OK,
)
async def list_app_namespaces(
    application_id: uuid.UUID,
    auth: CurrentAuth,
    db: DbSession,
) -> NamespaceListResponse:
    """List namespaces belonging to an application owned by the authenticated user."""
    try:
        items = await list_namespaces(
            db,
            owner_id=auth.user.id,
            application_id=application_id,
        )
    except ApplicationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found",
        ) from exc

    return NamespaceListResponse(
        items=[NamespaceResponse.model_validate(item) for item in items],
        total=len(items),
    )


@router.get(
    "/{namespace_id}",
    response_model=NamespaceResponse,
    status_code=status.HTTP_200_OK,
)
async def get_namespace(
    namespace_id: uuid.UUID,
    auth: CurrentAuth,
    db: DbSession,
) -> NamespaceResponse:
    """Retrieve a single namespace owned by the authenticated user."""
    try:
        ns = await get_owned_namespace(
            db,
            owner_id=auth.user.id,
            namespace_id=namespace_id,
        )
    except NamespaceNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Namespace not found",
        ) from exc

    return NamespaceResponse.model_validate(ns)


@router.patch(
    "/{namespace_id}",
    response_model=NamespaceResponse,
    status_code=status.HTTP_200_OK,
)
async def patch_namespace(
    namespace_id: uuid.UUID,
    payload: NamespaceUpdateRequest,
    auth: CsrfAuth,
    db: DbSession,
) -> NamespaceResponse:
    """Update name, slug, or description for an owned namespace."""
    try:
        ns = await update_namespace(
            db,
            owner_id=auth.user.id,
            namespace_id=namespace_id,
            name=payload.name,
            slug=payload.slug,
            description=payload.description,
            fields_set=payload.model_fields_set,
        )
    except NamespaceNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Namespace not found",
        ) from exc
    except DuplicateNamespaceSlugError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A namespace with this slug already exists in this application",
        ) from exc

    return NamespaceResponse.model_validate(ns)


@router.delete("/{namespace_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_namespace(
    namespace_id: uuid.UUID,
    auth: CsrfAuth,
    db: DbSession,
) -> Response:
    """Delete an owned namespace and cascade its child permissions and memories."""
    try:
        await delete_namespace(
            db,
            owner_id=auth.user.id,
            namespace_id=namespace_id,
        )
    except NamespaceNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Namespace not found",
        ) from exc

    return Response(status_code=status.HTTP_204_NO_CONTENT)
