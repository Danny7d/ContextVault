import uuid

from fastapi import APIRouter, HTTPException, Request, status

from app.api.dependencies import CsrfAuth, CurrentAuth, DbSession, get_request_settings
from app.schemas.agent import (
    ApiKeyCreateRequest,
    ApiKeyCreateResponse,
    ApiKeyListResponse,
    ApiKeyModeUpdateRequest,
    ApiKeyResponse,
)
from app.services.agent_service import (
    AgentNotFoundError,
    ApiKeyNotFoundError,
    create_api_key,
    get_owned_api_key,
    list_agent_api_keys,
    revoke_api_key,
)

agent_keys_router = APIRouter(
    prefix="/agents/{agent_id}/keys",
    tags=["api-keys"],
)
router = APIRouter(prefix="/keys", tags=["api-keys"])


@agent_keys_router.post(
    "",
    response_model=ApiKeyCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
async def issue_agent_api_key(
    agent_id: uuid.UUID,
    payload: ApiKeyCreateRequest,
    request: Request,
    auth: CsrfAuth,
    db: DbSession,
) -> ApiKeyCreateResponse:
    """Issue a new API key for an owned agent, returning the raw key once."""
    settings = get_request_settings(request)
    try:
        api_key, raw_key = await create_api_key(
            db,
            settings,
            owner_id=auth.user.id,
            agent_id=agent_id,
            name=payload.name,
            expires_at=payload.expires_at,
        )
    except AgentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Agent not found",
        ) from exc

    base = ApiKeyResponse.model_validate(api_key)
    return ApiKeyCreateResponse(**base.model_dump(), api_key=raw_key)


@agent_keys_router.get(
    "",
    response_model=ApiKeyListResponse,
    status_code=status.HTTP_200_OK,
)
async def list_keys_for_agent(
    agent_id: uuid.UUID,
    auth: CurrentAuth,
    db: DbSession,
) -> ApiKeyListResponse:
    """List non-secret API key metadata for an owned agent."""
    try:
        keys = await list_agent_api_keys(db, owner_id=auth.user.id, agent_id=agent_id)
    except AgentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Agent not found",
        ) from exc

    return ApiKeyListResponse(
        items=[ApiKeyResponse.model_validate(item) for item in keys],
        total=len(keys),
    )


@router.get(
    "/{key_id}",
    response_model=ApiKeyResponse,
    status_code=status.HTTP_200_OK,
)
async def get_api_key(
    key_id: uuid.UUID,
    auth: CurrentAuth,
    db: DbSession,
) -> ApiKeyResponse:
    """Retrieve non-secret metadata for an owned API key."""
    try:
        api_key = await get_owned_api_key(db, owner_id=auth.user.id, key_id=key_id)
    except ApiKeyNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="API key not found",
        ) from exc

    return ApiKeyResponse.model_validate(api_key)


@router.delete(
    "/{key_id}",
    response_model=ApiKeyResponse,
    status_code=status.HTTP_200_OK,
)
async def delete_or_revoke_api_key(
    key_id: uuid.UUID,
    auth: CsrfAuth,
    db: DbSession,
) -> ApiKeyResponse:
    """Immediately revoke an owned API key while retaining audit metadata."""
    try:
        api_key = await revoke_api_key(db, owner_id=auth.user.id, key_id=key_id)
    except ApiKeyNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="API key not found",
        ) from exc

    return ApiKeyResponse.model_validate(api_key)


@router.patch(
    "/{key_id}/mcp-mode",
    response_model=ApiKeyResponse,
    status_code=status.HTTP_200_OK,
)
async def update_api_key_mcp_mode(
    key_id: uuid.UUID,
    payload: ApiKeyModeUpdateRequest,
    auth: CsrfAuth,
    db: DbSession,
) -> ApiKeyResponse:
    """Change MCP mode only for a key owned by the authenticated human user."""
    try:
        api_key = await get_owned_api_key(db, owner_id=auth.user.id, key_id=key_id)
    except ApiKeyNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="API key not found",
        ) from exc
    api_key.mcp_mode = payload.mcp_mode
    await db.commit()
    await db.refresh(api_key)
    return ApiKeyResponse.model_validate(api_key)
