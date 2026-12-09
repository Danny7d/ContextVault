import uuid

from fastapi import APIRouter, HTTPException, Request, Response, status

from app.api.dependencies import CsrfAuth, CurrentAuth, DbSession
from app.schemas.mcp_integration import (
    McpIntegrationCreateRequest,
    McpIntegrationListResponse,
    McpIntegrationResponse,
)
from app.services.mcp_integration_service import (
    McpIntegrationConfigurationError,
    McpIntegrationConflictError,
    McpIntegrationNotFoundError,
    create_mcp_integration,
    disable_mcp_integration,
    list_mcp_integrations,
)

app_router = APIRouter(
    prefix="/apps/{application_id}/mcp-integrations",
    tags=["mcp-integrations"],
)
router = APIRouter(prefix="/mcp-integrations", tags=["mcp-integrations"])


@app_router.post("", response_model=McpIntegrationResponse, status_code=status.HTTP_201_CREATED)
async def create_integration(
    application_id: uuid.UUID,
    payload: McpIntegrationCreateRequest,
    request: Request,
    auth: CsrfAuth,
    db: DbSession,
) -> McpIntegrationResponse:
    public_url = request.app.state.settings.MCP_PUBLIC_URL
    if public_url is None:
        raise HTTPException(status_code=503, detail="MCP_PUBLIC_URL is not configured")
    if payload.audience != public_url:
        raise HTTPException(
            status_code=422,
            detail="audience must exactly match the configured MCP_PUBLIC_URL",
        )
    try:
        return await create_mcp_integration(
            db,
            owner_id=auth.user.id,
            application_id=application_id,
            payload=payload,
        )
    except McpIntegrationNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Application not found") from exc
    except McpIntegrationConfigurationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except McpIntegrationConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app_router.get("", response_model=McpIntegrationListResponse)
async def get_integrations(
    application_id: uuid.UUID,
    auth: CurrentAuth,
    db: DbSession,
) -> McpIntegrationListResponse:
    try:
        items = await list_mcp_integrations(
            db,
            owner_id=auth.user.id,
            application_id=application_id,
        )
    except McpIntegrationNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Application not found") from exc
    return McpIntegrationListResponse(items=items, total=len(items))


@router.delete("/{integration_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_integration(
    integration_id: uuid.UUID,
    auth: CsrfAuth,
    db: DbSession,
) -> Response:
    try:
        await disable_mcp_integration(
            db,
            owner_id=auth.user.id,
            integration_id=integration_id,
        )
    except McpIntegrationNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Integration not found") from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
