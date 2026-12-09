import logging
import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.agent import Agent, ApiKey, Namespace
from app.models.mcp_integration import McpIntegration, McpIntegrationNamespace
from app.models.user import Application
from app.schemas.mcp_integration import (
    McpIntegrationCreateRequest,
    McpIntegrationResponse,
)

logger = logging.getLogger(__name__)


class McpIntegrationNotFoundError(Exception):
    """Integration is absent or not owned by the current control-plane user."""


class McpIntegrationConflictError(Exception):
    """An integration name or identity binding is already configured."""


class McpIntegrationConfigurationError(Exception):
    """The requested agent, API key, or namespace does not match the application."""


def serialize_integration(integration: McpIntegration) -> McpIntegrationResponse:
    return McpIntegrationResponse(
        id=integration.id,
        application_id=integration.application_id,
        agent_id=integration.agent_id,
        api_key_id=integration.api_key_id,
        name=integration.name,
        issuer_url=integration.issuer_url,
        audience=integration.audience,
        subject_mapping=integration.subject_mapping,
        required_scopes=list(integration.required_scopes or []),
        namespace_ids=sorted(row.namespace_id for row in integration.namespaces),
        tenant_claim=integration.tenant_claim,
        shared_memory_read=integration.shared_memory_read,
        is_active=integration.is_active,
        created_at=integration.created_at,
    )


async def create_mcp_integration(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    application_id: uuid.UUID,
    payload: McpIntegrationCreateRequest,
) -> McpIntegrationResponse:
    application = await db.scalar(
        select(Application).where(
            Application.id == application_id,
            Application.user_id == owner_id,
        )
    )
    if application is None:
        raise McpIntegrationNotFoundError("Application not found")

    agent = await db.scalar(
        select(Agent).where(
            Agent.id == payload.agent_id,
            Agent.application_id == application.id,
        )
    )
    api_key = await db.scalar(
        select(ApiKey).where(
            ApiKey.id == payload.api_key_id,
            ApiKey.agent_id == payload.agent_id,
            ApiKey.application_id == application.id,
        )
    )
    now = datetime.now(UTC)
    if (
        agent is None
        or api_key is None
        or not agent.is_active
        or api_key.revoked_at is not None
        or (api_key.expires_at is not None and api_key.expires_at <= now)
    ):
        raise McpIntegrationConfigurationError(
            "An active agent and its active API key are required"
        )

    namespaces = (
        await db.scalars(
            select(Namespace).where(
                Namespace.id.in_(payload.namespace_ids),
                Namespace.application_id == application.id,
            )
        )
    ).all()
    if len({ns.id for ns in namespaces}) != len(set(payload.namespace_ids)):
        raise McpIntegrationConfigurationError(
            "Every allowed namespace must belong to the selected application"
        )

    integration = McpIntegration(
        application_id=application.id,
        agent_id=agent.id,
        api_key_id=api_key.id,
        name=payload.name,
        issuer_url=payload.issuer_url,
        jwks_uri=payload.jwks_uri,
        audience=payload.audience,
        subject_mapping=payload.subject_mapping,
        required_scopes=payload.required_scopes,
        tenant_claim=payload.tenant_claim,
        shared_memory_read=payload.shared_memory_read,
        namespaces=[
            McpIntegrationNamespace(
                namespace_id=namespace.id,
                application_id=application.id,
            )
            for namespace in namespaces
        ],
    )
    db.add(integration)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise McpIntegrationConflictError(
            "An integration with this configuration already exists"
        ) from exc

    await db.refresh(integration)
    await db.refresh(integration, attribute_names=["namespaces"])
    logger.info(
        "Created MCP integration_id=%s application_id=%s agent_id=%s",
        integration.id,
        integration.application_id,
        integration.agent_id,
    )
    return serialize_integration(integration)


async def list_mcp_integrations(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    application_id: uuid.UUID,
) -> list[McpIntegrationResponse]:
    owned_app = await db.scalar(
        select(Application.id).where(
            Application.id == application_id,
            Application.user_id == owner_id,
        )
    )
    if owned_app is None:
        raise McpIntegrationNotFoundError("Application not found")
    integrations = (
        await db.scalars(
            select(McpIntegration)
            .options(selectinload(McpIntegration.namespaces))
            .where(McpIntegration.application_id == application_id)
            .order_by(McpIntegration.created_at.desc(), McpIntegration.id.desc())
        )
    ).all()
    return [serialize_integration(item) for item in integrations]


async def disable_mcp_integration(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    integration_id: uuid.UUID,
) -> None:
    integration = await db.scalar(
        select(McpIntegration)
        .join(Application, Application.id == McpIntegration.application_id)
        .where(
            McpIntegration.id == integration_id,
            Application.user_id == owner_id,
        )
    )
    if integration is None:
        raise McpIntegrationNotFoundError("Integration not found")
    integration.is_active = False
    await db.commit()
    logger.info(
        "Disabled MCP integration_id=%s application_id=%s",
        integration.id,
        integration.application_id,
    )
