import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent import Agent, AgentNamespacePermission, ApiKey
from app.models.mcp_integration import McpIntegration, McpIntegrationNamespace
from app.models.project import Project
from app.models.user import Application, User
from app.schemas.memory import MemoryCreateRequest, MemorySearchRequest, MemoryUpdateRequest
from app.schemas.project import (
    ProjectCreateRequest,
    ProjectEventCreateRequest,
    ProjectStatePayload,
    ProjectStateUpdateRequest,
)
from app.services.embedding_service import get_embedding_provider
from app.services.mcp_identity import McpPrincipal, current_mcp_principal
from app.services.memory_service import (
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
from app.services.project_service import (
    ProjectConflictError,
    ProjectNotFoundError,
    ProjectPermissionDeniedError,
    ProjectStateConflictError,
    append_event_for_agent,
    create_project_for_agent,
    ensure_project_for_agent,
    get_project_by_ref_for_agent,
    get_project_context_for_agent,
    list_projects_for_agent,
    update_state_for_agent,
)
from app.services.retrieval_service import search_memories_for_agent
from app.services.subject_token_service import SubjectScope

logger = logging.getLogger(__name__)
MAX_MCP_SEARCH_LIMIT = 20
MAX_MCP_PROJECT_PAGE_SIZE = 100
MAX_MCP_CONTEXT_EVENTS = 10
MCP_INSTRUCTIONS = (
    "ContextVault is an authenticated memory and project-context service. "
    "Memory tools operate only on the caller's verified subject. Project context "
    "is visible only through the configured agent's namespace permissions."
)

mcp = MCPServer(
    "ContextVault",
    title="ContextVault memory and project context",
    version="1.0.0",
    instructions=MCP_INSTRUCTIONS,
)


def build_mcp_server() -> MCPServer:
    """Build an isolated MCP server/session manager for one FastAPI app instance."""
    server = MCPServer(
        "ContextVault",
        title="ContextVault memory and project context",
        version="1.0.0",
        instructions=MCP_INSTRUCTIONS,
    )
    for handler in (
        create_memory,
        search_memories,
        get_memory,
        update_memory,
        delete_memory,
        create_project,
        get_or_create_project,
        list_projects,
        get_project_context,
        update_project_state,
        append_project_event,
        session_briefing,
    ):
        server.add_tool(handler)
    return server


@dataclass(frozen=True)
class McpToolRuntime:
    integration: McpIntegration | None
    agent: Agent
    namespace_ids: frozenset[uuid.UUID]
    subject_scope: SubjectScope | None


def _request_dependencies() -> tuple[McpPrincipal, Any, Any, Any]:
    principal = current_mcp_principal()
    application = principal.app
    if application is None:
        raise ToolError("MCP request context is unavailable")
    return (
        principal,
        application.state.settings,
        application.state.session_factory,
        application,
    )


async def _resolve_runtime(
    db: AsyncSession,
    principal: McpPrincipal,
    *,
    operation: Literal["read", "write", "delete"],
    namespace_id: uuid.UUID | None = None,
) -> McpToolRuntime:
    if principal.integration_id is None:
        row = (
            await db.execute(
                select(Agent, ApiKey, Application, User)
                .select_from(Agent)
                .join(ApiKey, ApiKey.id == principal.api_key_id)
                .join(Application, Application.id == principal.application_id)
                .join(User, User.id == Application.user_id)
                .where(
                    Agent.id == principal.agent_id,
                    Agent.application_id == principal.application_id,
                    ApiKey.agent_id == Agent.id,
                    ApiKey.application_id == Agent.application_id,
                )
                .with_for_update(of=(Agent, ApiKey, Application, User))
            )
        ).first()
        if row is None:
            raise ToolError("API key is no longer authorized")
        agent, api_key, _application, owner = row
        now = datetime.now(UTC)
        if (
            not agent.is_active
            or not owner.is_active
            or api_key.revoked_at is not None
            or (api_key.expires_at is not None and api_key.expires_at <= now)
            or api_key.mcp_mode != principal.api_key_mode
        ):
            raise ToolError("API key is no longer authorized")
        subject_scope = principal.subject_scope
        if subject_scope is not None and operation not in subject_scope.operations:
            raise ToolError("Subject token does not authorize this operation")

        permission_column = {
            "read": AgentNamespacePermission.can_read,
            "write": AgentNamespacePermission.can_write,
            "delete": AgentNamespacePermission.can_delete,
        }[operation]
        permission_rows = (
            await db.execute(
                select(AgentNamespacePermission.namespace_id).where(
                    AgentNamespacePermission.agent_id == agent.id,
                    AgentNamespacePermission.application_id == agent.application_id,
                )
            )
        ).all()
        all_permitted_namespace_ids = {row[0] for row in permission_rows}
        if namespace_id is not None and namespace_id not in all_permitted_namespace_ids:
            raise ToolError("Namespace is not authorized")
        candidates = all_permitted_namespace_ids if namespace_id is None else {namespace_id}
        authorized_namespace_ids = (
            set(
                await db.scalars(
                    select(AgentNamespacePermission.namespace_id).where(
                        AgentNamespacePermission.agent_id == agent.id,
                        AgentNamespacePermission.application_id == agent.application_id,
                        AgentNamespacePermission.namespace_id.in_(candidates),
                        permission_column.is_(True),
                    )
                )
            )
            if candidates
            else set()
        )
        if subject_scope is not None:
            authorized_namespace_ids.intersection_update(subject_scope.namespace_ids)
        if api_key.mcp_mode == "developer" and principal.subject_scope is None:
            # Developer-mode keys are trusted agent identities: namespace
            # permissions are the boundary, so memory access is agent-scoped
            # across all subjects (writes land as shared subject_id=NULL rows
            # unless the caller tags a subject explicitly).
            return McpToolRuntime(
                integration=None,
                agent=agent,
                namespace_ids=frozenset(authorized_namespace_ids),
                subject_scope=None,
            )
        runtime_scope = SubjectScope(
            subject_id=principal.subject_id,
            namespace_ids=frozenset(authorized_namespace_ids),
            operations=frozenset({operation}),
            include_shared=False,
            token_id=(subject_scope.token_id if subject_scope else f"mcp:developer:{api_key.id}"),
            expires_at=(subject_scope.expires_at if subject_scope else now + timedelta(days=36500)),
        )
        return McpToolRuntime(
            integration=None,
            agent=agent,
            namespace_ids=frozenset(authorized_namespace_ids),
            subject_scope=runtime_scope,
        )

    row = (
        await db.execute(
            select(McpIntegration, Agent, ApiKey, Application, User)
            .join(Agent, Agent.id == McpIntegration.agent_id)
            .join(ApiKey, ApiKey.id == McpIntegration.api_key_id)
            .join(Application, Application.id == McpIntegration.application_id)
            .join(User, User.id == Application.user_id)
            .where(
                McpIntegration.id == principal.integration_id,
                McpIntegration.application_id == principal.application_id,
                McpIntegration.agent_id == principal.agent_id,
                McpIntegration.api_key_id == principal.api_key_id,
                McpIntegration.is_active.is_(True),
            )
            # Hold the authorization rows until this tool operation's transaction
            # ends. Revocation/disable updates then serialize with the operation
            # instead of racing between the check and the service call.
            .with_for_update(of=(McpIntegration, Agent, ApiKey, Application, User))
        )
    ).first()
    if row is None:
        raise ToolError("Integration is no longer available")
    integration, agent, api_key, _application, owner = row
    now = datetime.now(UTC)
    if (
        not agent.is_active
        or not owner.is_active
        or api_key.revoked_at is not None
        or (api_key.expires_at is not None and api_key.expires_at <= now)
    ):
        raise ToolError("Integration is no longer authorized")

    allowed_namespace_ids = set(
        await db.scalars(
            select(McpIntegrationNamespace.namespace_id).where(
                McpIntegrationNamespace.integration_id == integration.id,
                McpIntegrationNamespace.application_id == integration.application_id,
            )
        )
    )
    if namespace_id is not None and namespace_id not in allowed_namespace_ids:
        raise ToolError("Namespace is not authorized")
    candidates = allowed_namespace_ids if namespace_id is None else {namespace_id}
    permission_column = {
        "read": AgentNamespacePermission.can_read,
        "write": AgentNamespacePermission.can_write,
        "delete": AgentNamespacePermission.can_delete,
    }[operation]
    authorized_namespace_ids = (
        set(
            await db.scalars(
                select(AgentNamespacePermission.namespace_id)
                .where(
                    AgentNamespacePermission.agent_id == agent.id,
                    AgentNamespacePermission.application_id == agent.application_id,
                    AgentNamespacePermission.namespace_id.in_(candidates),
                    permission_column.is_(True),
                )
                .with_for_update(of=AgentNamespacePermission)
            )
        )
        if candidates
        else set()
    )

    scope = SubjectScope(
        subject_id=principal.subject_id,
        namespace_ids=frozenset(authorized_namespace_ids),
        operations=frozenset({operation}),
        include_shared=(operation == "read" and integration.shared_memory_read),
        token_id=f"mcp:{integration.id}",
        expires_at=now + timedelta(minutes=5),
    )
    return McpToolRuntime(
        integration=integration,
        agent=agent,
        namespace_ids=frozenset(authorized_namespace_ids),
        subject_scope=scope,
    )


def _ensure_project_tools_allowed(principal: McpPrincipal) -> None:
    if principal.api_key_mode == "customer" or principal.subject_scope is not None:
        raise ToolError("Project tools are not available with customer-scoped access")


async def _configured_project_namespace_ids(
    db: AsyncSession,
    principal: McpPrincipal,
) -> set[uuid.UUID]:
    return set(
        await db.scalars(
            select(McpIntegrationNamespace.namespace_id).where(
                McpIntegrationNamespace.integration_id == principal.integration_id,
                McpIntegrationNamespace.application_id == principal.application_id,
            )
        )
    )


async def _ensure_project_integration_scope(
    db: AsyncSession,
    *,
    principal: McpPrincipal,
    project_id: uuid.UUID,
) -> None:
    project = await db.scalar(
        select(Project).where(
            Project.id == project_id,
            Project.application_id == principal.application_id,
        )
    )
    if project is None:
        raise ProjectNotFoundError("Project not found")
    if principal.integration_id is None:
        has_agent_namespace = await db.scalar(
            select(AgentNamespacePermission.namespace_id).where(
                AgentNamespacePermission.agent_id == principal.agent_id,
                AgentNamespacePermission.application_id == principal.application_id,
                AgentNamespacePermission.namespace_id == project.namespace_id,
            )
        )
        if has_agent_namespace is not None:
            return
    elif project.namespace_id in await _configured_project_namespace_ids(db, principal):
        return
    else:
        raise ProjectNotFoundError("Project not found")


def _memory_result(memory: Any) -> dict[str, Any]:
    return {
        "id": str(memory.id),
        "namespace_id": str(memory.namespace_id),
        "content": memory.content,
        "metadata": memory.metadata,
        "tags": memory.tags,
        "importance_score": memory.importance_score,
        "version": memory.version,
        "expires_at": memory.expires_at.isoformat() if memory.expires_at else None,
        "created_at": memory.created_at.isoformat(),
        "updated_at": memory.updated_at.isoformat(),
        "deduplicated": getattr(memory, "deduplicated", False),
    }


def _memory_search_result(item: Any) -> dict[str, Any]:
    return {
        "id": str(item.memory_id),
        "namespace_id": str(item.namespace_id),
        "content": item.content,
        "metadata": item.metadata,
        "tags": item.tags,
        "importance_score": item.importance_score,
        "relevance_score": item.relevance_score,
        "expires_at": item.expires_at.isoformat() if item.expires_at else None,
        "created_at": item.created_at.isoformat(),
        "updated_at": item.updated_at.isoformat(),
    }


def _expected_memory_tool_error(exc: Exception) -> ToolError:
    if isinstance(exc, MemoryNotFoundError):
        return ToolError("Memory not found")
    if isinstance(exc, (MemoryPermissionDeniedError, MemoryNamespaceNotFoundError)):
        return ToolError("Memory operation is not authorized")
    if isinstance(exc, MemoryVersionConflictError):
        return ToolError("Memory version conflict")
    return ToolError("Memory operation failed")


@mcp.tool()
async def create_memory(
    namespace_id: uuid.UUID,
    content: str,
    metadata: dict[str, Any] | None = None,
    tags: list[str] | None = None,
    importance_score: float = 0.5,
    expires_at: datetime | None = None,
) -> dict[str, Any]:
    """Create a memory in an authorized namespace.

    Developer-mode keys share the namespace across all agents: memories are
    written as shared (subject_id=NULL) rows visible to every authorized agent.
    Customer-scoped tokens always write under their verified subject.
    """
    principal, settings, session_factory, application = _request_dependencies()
    try:
        async with session_factory() as db:
            runtime = await _resolve_runtime(
                db, principal, operation="write", namespace_id=namespace_id
            )
            payload = MemoryCreateRequest(
                namespace_id=namespace_id,
                content=content,
                metadata=metadata or {},
                tags=tags or [],
                importance_score=importance_score,
                expires_at=expires_at,
            )
            memory, _replayed = await create_memory_for_agent(
                db,
                session_factory=session_factory,
                settings=settings,
                embedding_provider=(
                    application.state.embedding_provider
                    if getattr(application.state, "embedding_provider", None) is not None
                    else get_embedding_provider(settings)
                ),
                agent=runtime.agent,
                payload=payload,
                idempotency_key=None,
                subject_scope=runtime.subject_scope,
            )
            return _memory_result(memory)
    except ToolError:
        raise
    except Exception as exc:
        logger.warning("MCP create_memory failed: %s", type(exc).__name__)
        raise _expected_memory_tool_error(exc) from exc


@mcp.tool()
async def search_memories(
    query: str,
    namespace_id: uuid.UUID | None = None,
    tags: list[str] | None = None,
    created_after: datetime | None = None,
    created_before: datetime | None = None,
    limit: int = 10,
) -> dict[str, Any]:
    """Search memories using ContextVault's filtered hybrid retrieval.

    Developer-mode keys search across all subjects in authorized namespaces.
    Customer-scoped tokens always search only their verified subject.
    """
    if not 1 <= limit <= MAX_MCP_SEARCH_LIMIT:
        raise ToolError(f"limit must be between 1 and {MAX_MCP_SEARCH_LIMIT}")
    principal, settings, session_factory, application = _request_dependencies()
    try:
        async with session_factory() as db:
            runtime = await _resolve_runtime(
                db,
                principal,
                operation="read",
                namespace_id=namespace_id,
            )
            request = MemorySearchRequest(
                query=query,
                namespace_id=namespace_id,
                subject_id=None,
                tags=tags,
                created_after=created_after,
                created_before=created_before,
                limit=limit,
                offset=0,
            )
            result = await search_memories_for_agent(
                db,
                settings=settings,
                embedding_provider=(
                    application.state.embedding_provider
                    if getattr(application.state, "embedding_provider", None) is not None
                    else get_embedding_provider(settings)
                ),
                agent=runtime.agent,
                payload=request,
                subject_scope=runtime.subject_scope,
            )
            return {
                "query": result.query,
                "items": [_memory_search_result(item) for item in result.items],
                "total": result.total,
            }
    except ToolError:
        raise
    except Exception as exc:
        logger.warning("MCP search_memories failed: %s", type(exc).__name__)
        raise _expected_memory_tool_error(exc) from exc


@mcp.tool()
async def get_memory(memory_id: uuid.UUID) -> dict[str, Any]:
    """Retrieve one memory belonging to the authenticated user."""
    principal, _settings, session_factory, _application = _request_dependencies()
    try:
        async with session_factory() as db:
            runtime = await _resolve_runtime(db, principal, operation="read")
            memory = await get_memory_for_agent(
                db,
                agent=runtime.agent,
                memory_id=memory_id,
                subject_scope=runtime.subject_scope,
            )
            return _memory_result(memory)
    except ToolError:
        raise
    except Exception as exc:
        logger.warning("MCP get_memory failed: %s", type(exc).__name__)
        raise _expected_memory_tool_error(exc) from exc


@mcp.tool()
async def update_memory(
    memory_id: uuid.UUID,
    content: str | None = None,
    metadata: dict[str, Any] | None = None,
    tags: list[str] | None = None,
    importance_score: float | None = None,
    expires_at: datetime | None = None,
    expected_version: int | None = None,
) -> dict[str, Any]:
    """Update mutable fields of one of the authenticated user's memories."""
    principal, settings, session_factory, application = _request_dependencies()
    try:
        payload = MemoryUpdateRequest.model_validate(
            {
                key: value
                for key, value in {
                    "content": content,
                    "metadata": metadata,
                    "tags": tags,
                    "importance_score": importance_score,
                    "expires_at": expires_at,
                    "expected_version": expected_version,
                }.items()
                if value is not None
            }
        )
        async with session_factory() as db:
            runtime = await _resolve_runtime(db, principal, operation="write")
            memory = await update_memory_for_agent(
                db,
                settings=settings,
                embedding_provider=(
                    application.state.embedding_provider
                    if getattr(application.state, "embedding_provider", None) is not None
                    else get_embedding_provider(settings)
                ),
                agent=runtime.agent,
                memory_id=memory_id,
                payload=payload,
                subject_scope=runtime.subject_scope,
            )
            return _memory_result(memory)
    except ToolError:
        raise
    except Exception as exc:
        logger.warning("MCP update_memory failed: %s", type(exc).__name__)
        raise _expected_memory_tool_error(exc) from exc


@mcp.tool()
async def delete_memory(memory_id: uuid.UUID) -> dict[str, bool]:
    """Delete one of the authenticated user's memories when the namespace grants delete."""
    principal, _settings, session_factory, _application = _request_dependencies()
    try:
        async with session_factory() as db:
            runtime = await _resolve_runtime(db, principal, operation="delete")
            await delete_memory_for_agent(
                db,
                agent=runtime.agent,
                memory_id=memory_id,
                subject_scope=runtime.subject_scope,
            )
            return {"deleted": True}
    except ToolError:
        raise
    except Exception as exc:
        logger.warning("MCP delete_memory failed: %s", type(exc).__name__)
        raise _expected_memory_tool_error(exc) from exc


@mcp.tool()
async def create_project(
    name: str,
    description: str | None = None,
    status: Literal["active", "on_hold", "completed", "archived"] = "active",
) -> dict[str, Any]:
    """Create a project with its dedicated namespace, initial state, and event.

    Available to developer-mode API keys only; the creating agent automatically
    receives read/write permission on the project's namespace. OAuth integrations
    cannot create projects because their namespace allowlist is fixed at setup.
    """
    principal, _settings, session_factory, _application = _request_dependencies()
    _ensure_project_tools_allowed(principal)
    if principal.integration_id is not None:
        raise ToolError("Project creation is not available to OAuth integrations")
    try:
        payload = ProjectCreateRequest(
            name=name,
            description=description,
            status=status,
        )
    except Exception as exc:
        raise ToolError(f"Invalid project payload: {exc}") from exc
    try:
        async with session_factory() as db:
            runtime = await _resolve_runtime(db, principal, operation="write")
            project = await create_project_for_agent(db, agent=runtime.agent, payload=payload)
            return project.model_dump(mode="json")
    except ProjectConflictError as exc:
        raise ToolError(str(exc)) from exc
    except ProjectPermissionDeniedError as exc:
        raise ToolError("Project operation is not authorized") from exc
    except ToolError:
        raise
    except Exception as exc:
        logger.warning("MCP create_project failed: %s", type(exc).__name__)
        raise ToolError("Project creation failed") from exc


@mcp.tool()
async def get_or_create_project(
    name: str,
    description: str | None = None,
    slug: str | None = None,
    external_ref: str | None = None,
    status: Literal["active", "on_hold", "completed", "archived"] = "active",
) -> dict[str, Any]:
    """Get-or-create a project resolved by external_ref, then slug, then name.

    Pass a stable external_ref (e.g. the repository's git remote URL) so every
    agent converges on the same project. Returns {"project": ..., "created": bool}.
    Developer-mode API keys only.
    """
    principal, _settings, session_factory, _application = _request_dependencies()
    _ensure_project_tools_allowed(principal)
    if principal.integration_id is not None:
        raise ToolError("Project creation is not available to OAuth integrations")
    try:
        payload = ProjectCreateRequest(
            name=name,
            description=description,
            slug=slug,
            external_ref=external_ref,
            status=status,
        )
    except Exception as exc:
        raise ToolError(f"Invalid project payload: {exc}") from exc
    try:
        async with session_factory() as db:
            runtime = await _resolve_runtime(db, principal, operation="write")
            result = await ensure_project_for_agent(
                db, agent=runtime.agent, payload=payload
            )
            return result.model_dump(mode="json")
    except ProjectConflictError as exc:
        raise ToolError(str(exc)) from exc
    except ProjectPermissionDeniedError as exc:
        raise ToolError("Project operation is not authorized") from exc
    except ToolError:
        raise
    except Exception as exc:
        logger.warning("MCP get_or_create_project failed: %s", type(exc).__name__)
        raise ToolError("Project operation failed") from exc


@mcp.tool()
async def list_projects(limit: int = 20, offset: int = 0) -> dict[str, Any]:
    """List projects in this integration's authorized namespaces."""
    if not 1 <= limit <= MAX_MCP_PROJECT_PAGE_SIZE or offset < 0:
        raise ToolError("limit must be 1-100 and offset must be non-negative")
    principal, _settings, session_factory, _application = _request_dependencies()
    _ensure_project_tools_allowed(principal)
    try:
        async with session_factory() as db:
            runtime = await _resolve_runtime(db, principal, operation="read")
            items, total = await list_projects_for_agent(
                db,
                agent=runtime.agent,
                limit=limit,
                offset=offset,
                namespace_ids=set(runtime.namespace_ids),
            )
            return {
                "items": [item.model_dump(mode="json") for item in items],
                "total": total,
                "limit": limit,
                "offset": offset,
                "has_more": offset + len(items) < total,
            }
    except (ProjectPermissionDeniedError, ToolError) as exc:
        raise ToolError("Project operation is not authorized") from exc
    except Exception as exc:
        logger.warning("MCP list_projects failed: %s", type(exc).__name__)
        raise ToolError("Project operation failed") from exc


@mcp.tool()
async def get_project_context(
    project_id: uuid.UUID,
    events_limit: int = MAX_MCP_CONTEXT_EVENTS,
) -> dict[str, Any]:
    """Get structured project state and a bounded number of recent project events."""
    if not 1 <= events_limit <= MAX_MCP_CONTEXT_EVENTS:
        raise ToolError(f"events_limit must be between 1 and {MAX_MCP_CONTEXT_EVENTS}")
    principal, _settings, session_factory, _application = _request_dependencies()
    _ensure_project_tools_allowed(principal)
    try:
        async with session_factory() as db:
            runtime = await _resolve_runtime(db, principal, operation="read")
            await _ensure_project_integration_scope(db, principal=principal, project_id=project_id)
            result = await get_project_context_for_agent(
                db,
                agent=runtime.agent,
                project_id=project_id,
                recent_events_limit=events_limit,
            )
            return result.model_dump(mode="json")
    except ProjectNotFoundError as exc:
        raise ToolError("Project not found") from exc
    except ProjectPermissionDeniedError as exc:
        raise ToolError("Project operation is not authorized") from exc
    except Exception as exc:
        logger.warning("MCP get_project_context failed: %s", type(exc).__name__)
        raise ToolError("Project operation failed") from exc


@mcp.tool()
async def update_project_state(
    project_id: uuid.UUID,
    state: dict[str, Any],
    expected_version: int,
) -> dict[str, Any]:
    """Replace structured project state; expected_version prevents lost updates."""
    principal, _settings, session_factory, _application = _request_dependencies()
    _ensure_project_tools_allowed(principal)
    try:
        state_payload = ProjectStatePayload.model_validate(state)
        payload = ProjectStateUpdateRequest(
            **state_payload.model_dump(mode="python"),
            expected_version=expected_version,
        )
        async with session_factory() as db:
            runtime = await _resolve_runtime(db, principal, operation="write")
            await _ensure_project_integration_scope(db, principal=principal, project_id=project_id)
            result = await update_state_for_agent(
                db,
                agent=runtime.agent,
                project_id=project_id,
                payload=payload,
            )
            return result.model_dump(mode="json")
    except ProjectStateConflictError as exc:
        raise ToolError("Project state version conflict; retrieve context and retry") from exc
    except ProjectNotFoundError as exc:
        raise ToolError("Project not found") from exc
    except ProjectPermissionDeniedError as exc:
        raise ToolError("Project operation is not authorized") from exc
    except ToolError:
        raise
    except Exception as exc:
        logger.warning("MCP update_project_state failed: %s", type(exc).__name__)
        raise ToolError("Project state update failed") from exc


@mcp.tool()
async def append_project_event(
    project_id: uuid.UUID,
    event_type: Literal[
        "decision_recorded",
        "task_started",
        "task_completed",
        "blocker_discovered",
        "architecture_changed",
        "note_added",
    ],
    payload: dict[str, Any] | None = None,
    summary: str | None = None,
) -> dict[str, Any]:
    """Append an agent-authored project event; system event types are not accepted."""
    principal, _settings, session_factory, _application = _request_dependencies()
    _ensure_project_tools_allowed(principal)
    try:
        event_payload = ProjectEventCreateRequest(
            event_type=event_type,
            payload=payload or {},
            summary=summary,
        )
        async with session_factory() as db:
            runtime = await _resolve_runtime(db, principal, operation="write")
            await _ensure_project_integration_scope(db, principal=principal, project_id=project_id)
            result = await append_event_for_agent(
                db,
                agent=runtime.agent,
                project_id=project_id,
                payload=event_payload,
            )
            return result.model_dump(mode="json")
    except ProjectNotFoundError as exc:
        raise ToolError("Project not found") from exc
    except ProjectPermissionDeniedError as exc:
        raise ToolError("Project operation is not authorized") from exc
    except ToolError:
        raise
    except Exception as exc:
        logger.warning("MCP append_project_event failed: %s", type(exc).__name__)
        raise ToolError("Project event append failed") from exc


MAX_MCP_BRIEFING_MEMORIES = 10


@mcp.tool()
async def session_briefing(
    project_ref: str | None = None,
    query: str | None = None,
    memory_limit: int = 5,
) -> dict[str, Any]:
    """One-call session start: project context plus relevant memories.

    Resolve a project by id, external_ref, slug, or name. Without project_ref,
    returns recent memories across all readable namespaces. When query is given,
    memories are ranked by hybrid search instead of recency. Developer-mode keys
    see memories across all subjects in authorized namespaces.
    """
    if not 1 <= memory_limit <= MAX_MCP_BRIEFING_MEMORIES:
        raise ToolError(
            f"memory_limit must be between 1 and {MAX_MCP_BRIEFING_MEMORIES}"
        )
    principal, settings, session_factory, application = _request_dependencies()
    try:
        async with session_factory() as db:
            runtime = await _resolve_runtime(db, principal, operation="read")

            project_context = None
            namespace_id: uuid.UUID | None = None
            if project_ref is not None:
                _ensure_project_tools_allowed(principal)
                project = await get_project_by_ref_for_agent(
                    db, agent=runtime.agent, project_ref=project_ref
                )
                await _ensure_project_integration_scope(
                    db, principal=principal, project_id=project.id
                )
                project_context = await get_project_context_for_agent(
                    db,
                    agent=runtime.agent,
                    project_id=project.id,
                    recent_events_limit=MAX_MCP_CONTEXT_EVENTS,
                )
                namespace_id = project.namespace_id

            if query is not None:
                request = MemorySearchRequest(
                    query=query,
                    namespace_id=namespace_id,
                    subject_id=None,
                    limit=memory_limit,
                    offset=0,
                )
                search_result = await search_memories_for_agent(
                    db,
                    settings=settings,
                    embedding_provider=(
                        application.state.embedding_provider
                        if getattr(application.state, "embedding_provider", None)
                        is not None
                        else get_embedding_provider(settings)
                    ),
                    agent=runtime.agent,
                    payload=request,
                    subject_scope=runtime.subject_scope,
                )
                memories = {
                    "items": [
                        _memory_search_result(item) for item in search_result.items
                    ],
                    "total": search_result.total,
                }
            else:
                items, total = await list_memories_for_agent(
                    db,
                    agent=runtime.agent,
                    namespace_id=namespace_id,
                    subject_id=None,
                    tags=None,
                    created_after=None,
                    created_before=None,
                    expires_before=None,
                    limit=memory_limit,
                    offset=0,
                    subject_scope=runtime.subject_scope,
                )
                memories = {
                    "items": [_memory_result(item) for item in items],
                    "total": total,
                }

            return {
                "project": (
                    project_context.model_dump(mode="json")
                    if project_context is not None
                    else None
                ),
                "memories": memories,
            }
    except ToolError:
        raise
    except (ProjectNotFoundError, ProjectPermissionDeniedError) as exc:
        raise ToolError("Project not found or not authorized") from exc
    except Exception as exc:
        logger.warning("MCP session_briefing failed: %s", type(exc).__name__)
        raise ToolError("Session briefing failed") from exc
