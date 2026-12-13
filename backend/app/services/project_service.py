import logging
import uuid

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import slugify_name
from app.models.agent import Agent, AgentNamespacePermission, Namespace
from app.models.project import Project, ProjectEvent, ProjectState
from app.schemas.project import (
    EnsureProjectResponse,
    ProjectContextResponse,
    ProjectCreateRequest,
    ProjectEventCreateRequest,
    ProjectEventResponse,
    ProjectResponse,
    ProjectStateResponse,
    ProjectStateUpdateRequest,
    ProjectUpdateRequest,
)
from app.services.agent_service import (
    NamespaceAccessDeniedError,
    NamespaceOperation,
    authorize_namespace_access,
)

logger = logging.getLogger(__name__)


class ProjectNotFoundError(Exception):
    """Raised when a project does not exist inside the agent's application."""


class ProjectPermissionDeniedError(Exception):
    """Raised when the agent lacks namespace permission for the project operation."""


class ProjectConflictError(Exception):
    """Raised on unique-constraint violations (duplicate name or namespace slug)."""


class ProjectStateConflictError(Exception):
    """Raised when `expected_version` does not match the current state version."""


def serialize_project(project: Project, *, state_version: int) -> ProjectResponse:
    """Serialize a project row without exposing internal-only fields."""
    return ProjectResponse(
        id=project.id,
        application_id=project.application_id,
        namespace_id=project.namespace_id,
        name=project.name,
        slug=project.slug,
        external_ref=project.external_ref,
        description=project.description,
        status=project.status,
        state_version=state_version,
        created_at=project.created_at,
        updated_at=project.updated_at,
    )


def serialize_state(state: ProjectState) -> ProjectStateResponse:
    """Serialize the structured project state document."""
    return ProjectStateResponse(
        project_id=state.project_id,
        objective=state.objective,
        technology_stack=list(state.technology_stack or []),
        decisions=list(state.decisions or []),
        completed_work=list(state.completed_work or []),
        work_in_progress=list(state.work_in_progress or []),
        outstanding_tasks=list(state.outstanding_tasks or []),
        blockers=list(state.blockers or []),
        next_actions=list(state.next_actions or []),
        version=state.version,
        updated_at=state.updated_at,
    )


def serialize_event(event: ProjectEvent) -> ProjectEventResponse:
    """Serialize an append-only project event."""
    return ProjectEventResponse(
        id=event.id,
        project_id=event.project_id,
        event_type=event.event_type,
        actor_agent_id=event.actor_agent_id,
        payload=dict(event.payload or {}),
        created_at=event.created_at,
    )


async def _get_project_and_namespace(
    db: AsyncSession,
    *,
    agent: Agent,
    project_id: uuid.UUID,
) -> tuple[Project, Namespace, ProjectState]:
    """Fetch a project inside the agent's application with its namespace and state."""
    row = (
        await db.execute(
            select(Project, Namespace, ProjectState)
            .join(Namespace, Project.namespace_id == Namespace.id)
            .join(ProjectState, ProjectState.project_id == Project.id)
            .where(
                Project.id == project_id,
                Project.application_id == agent.application_id,
                Namespace.application_id == agent.application_id,
            )
        )
    ).first()
    if row is None:
        raise ProjectNotFoundError("Project not found")
    return row[0], row[1], row[2]


async def _authorize_project(
    db: AsyncSession,
    *,
    agent: Agent,
    namespace: Namespace,
    operation: NamespaceOperation,
) -> None:
    """Map namespace permission failures onto project-scoped errors."""
    try:
        await authorize_namespace_access(db, agent=agent, namespace=namespace, operation=operation)
    except NamespaceAccessDeniedError as exc:
        raise ProjectPermissionDeniedError(str(exc)) from exc


async def _resolve_namespace_slug(db: AsyncSession, *, application_id: uuid.UUID, name: str) -> str:
    """Derive a unique `project-`-prefixed namespace slug inside the application."""
    base = slugify_name(f"project-{name}") or "project"
    slug = base[:115]
    existing = await db.scalar(
        select(Namespace.id).where(
            Namespace.application_id == application_id,
            Namespace.slug == slug,
        )
    )
    if existing is None:
        return slug
    suffix = uuid.uuid4().hex[:8]
    return f"{slug[:111]}-{suffix}"


async def _resolve_project_slug(
    db: AsyncSession,
    *,
    application_id: uuid.UUID,
    name: str,
    requested_slug: str | None,
) -> str:
    """Derive a unique project slug; an explicit request is used verbatim."""
    if requested_slug is not None:
        return requested_slug
    base = slugify_name(name) or "project"
    slug = base[:115]
    existing = await db.scalar(
        select(Project.id).where(
            Project.application_id == application_id,
            Project.slug == slug,
        )
    )
    if existing is None:
        return slug
    suffix = uuid.uuid4().hex[:8]
    return f"{slug[:111]}-{suffix}"


async def _create_project_records(
    db: AsyncSession,
    *,
    application_id: uuid.UUID,
    payload: ProjectCreateRequest,
    agent_id: uuid.UUID | None,
) -> tuple[Project, ProjectState, Namespace]:
    """Insert project, dedicated namespace, initial state, and creation event atomically.

    When `agent_id` is provided, that agent also receives read/write permission on the
    new namespace (used for agent-initiated creation). Owner-initiated creation passes
    `None`; access is then granted later through normal namespace permissions.
    """
    namespace = Namespace(
        application_id=application_id,
        name=payload.name,
        slug=await _resolve_namespace_slug(db, application_id=application_id, name=payload.name),
        description=payload.description,
    )
    try:
        db.add(namespace)
        await db.flush()

        project = Project(
            application_id=application_id,
            namespace_id=namespace.id,
            name=payload.name,
            slug=await _resolve_project_slug(
                db,
                application_id=application_id,
                name=payload.name,
                requested_slug=payload.slug,
            ),
            external_ref=payload.external_ref,
            description=payload.description,
            status=payload.status,
        )
        db.add(project)
        await db.flush()

        if agent_id is not None:
            db.add(
                AgentNamespacePermission(
                    application_id=application_id,
                    agent_id=agent_id,
                    namespace_id=namespace.id,
                    can_read=True,
                    can_write=True,
                    can_delete=False,
                )
            )
        state = ProjectState(project_id=project.id)
        db.add(state)
        db.add(
            ProjectEvent(
                project_id=project.id,
                application_id=application_id,
                event_type="project_created",
                actor_agent_id=agent_id,
                payload={"name": project.name, "status": project.status},
            )
        )
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise ProjectConflictError(
            "A project with this name, slug, or external reference already exists "
            "in this application"
        ) from exc

    await db.refresh(project)
    await db.refresh(state)
    return project, state, namespace


async def _find_project_by_ref(
    db: AsyncSession,
    *,
    application_id: uuid.UUID,
    project_ref: str,
) -> Project | None:
    """Resolve a project by id, external_ref, slug, or exact name (in that order)."""
    try:
        project_id = uuid.UUID(project_ref)
    except ValueError:
        project_id = None
    if project_id is not None:
        return await db.scalar(
            select(Project).where(
                Project.id == project_id,
                Project.application_id == application_id,
            )
        )
    return await db.scalar(
        select(Project).where(
            Project.application_id == application_id,
            (Project.external_ref == project_ref)
            | (Project.slug == project_ref)
            | (Project.name == project_ref),
        )
    )


async def get_project_by_ref_for_agent(
    db: AsyncSession,
    *,
    agent: Agent,
    project_ref: str,
) -> ProjectResponse:
    """Resolve a project by id/external_ref/slug/name and enforce read permission."""
    project = await _find_project_by_ref(
        db, application_id=agent.application_id, project_ref=project_ref
    )
    if project is None:
        raise ProjectNotFoundError("Project not found")
    _p, namespace, state = await _get_project_and_namespace(
        db, agent=agent, project_id=project.id
    )
    await _authorize_project(db, agent=agent, namespace=namespace, operation="read")
    return serialize_project(project, state_version=state.version)


async def ensure_project_for_agent(
    db: AsyncSession,
    *,
    agent: Agent,
    payload: ProjectCreateRequest,
) -> EnsureProjectResponse:
    """Get-or-create a project keyed by external_ref, then slug, then name.

    Agents call this at session start with a stable ref (e.g. a git remote URL) so
    every agent converges on the same project without coordinating out of band.
    """
    if not agent.is_active:
        raise ProjectPermissionDeniedError("Agent is inactive")

    existing: Project | None = None
    for ref in (payload.external_ref, payload.slug, payload.name):
        if ref is None:
            continue
        existing = await _find_project_by_ref(
            db, application_id=agent.application_id, project_ref=ref
        )
        if existing is not None:
            break
    if existing is not None:
        # If an external_ref was supplied and the name-matched project lacks it,
        # adopt the ref so future lookups resolve deterministically.
        if (
            payload.external_ref is not None
            and existing.external_ref is None
            and existing.external_ref != payload.external_ref
        ):
            existing.external_ref = payload.external_ref
            await db.commit()
            await db.refresh(existing)
        _p, _ns, state = await _get_project_and_namespace(
            db, agent=agent, project_id=existing.id
        )
        await _authorize_project(db, agent=agent, namespace=_ns, operation="read")
        return EnsureProjectResponse(
            project=serialize_project(existing, state_version=state.version),
            created=False,
        )

    project, state, _namespace = await _create_project_records(
        db,
        application_id=agent.application_id,
        payload=payload,
        agent_id=agent.id,
    )
    logger.info(
        "Ensured project_id=%s agent_id=%s created=True",
        project.id,
        agent.id,
    )
    return EnsureProjectResponse(
        project=serialize_project(project, state_version=state.version),
        created=True,
    )


async def create_project_for_agent(
    db: AsyncSession,
    *,
    agent: Agent,
    payload: ProjectCreateRequest,
) -> ProjectResponse:
    """Create a project, its dedicated namespace, initial state, and event atomically.

    Any active agent inside the application may create projects; all subsequent
    access is still gated by explicit namespace permissions.
    """
    if not agent.is_active:
        raise ProjectPermissionDeniedError("Agent is inactive")

    project, state, namespace = await _create_project_records(
        db,
        application_id=agent.application_id,
        payload=payload,
        agent_id=agent.id,
    )
    logger.info(
        "Created project_id=%s namespace_id=%s agent_id=%s",
        project.id,
        namespace.id,
        agent.id,
    )
    return serialize_project(project, state_version=state.version)


async def create_project_for_owner(
    db: AsyncSession,
    *,
    application_id: uuid.UUID,
    payload: ProjectCreateRequest,
) -> ProjectResponse:
    """Create a project on behalf of the application owner (control plane).

    No agent permission is granted automatically; owners assign agent access through
    the existing namespace permission endpoints.
    """
    project, state, namespace = await _create_project_records(
        db,
        application_id=application_id,
        payload=payload,
        agent_id=None,
    )
    logger.info(
        "Created project_id=%s namespace_id=%s via owner application_id=%s",
        project.id,
        namespace.id,
        application_id,
    )
    return serialize_project(project, state_version=state.version)


async def list_projects_for_application(
    db: AsyncSession,
    *,
    application_id: uuid.UUID,
    limit: int,
    offset: int,
) -> tuple[list[ProjectResponse], int]:
    """List all projects in an application for the owning human user."""
    total = int(
        (
            await db.scalar(
                select(func.count(Project.id)).where(Project.application_id == application_id)
            )
        )
        or 0
    )
    rows = (
        await db.execute(
            select(Project, ProjectState.version)
            .join(ProjectState, ProjectState.project_id == Project.id)
            .where(Project.application_id == application_id)
            .order_by(Project.created_at.desc(), Project.id.desc())
            .limit(limit)
            .offset(offset)
        )
    ).all()
    return [serialize_project(p, state_version=v) for p, v in rows], total


async def list_projects_for_agent(
    db: AsyncSession,
    *,
    agent: Agent,
    limit: int,
    offset: int,
    namespace_ids: set[uuid.UUID] | None = None,
) -> tuple[list[ProjectResponse], int]:
    """List projects whose dedicated namespaces the agent can read."""
    if not agent.is_active:
        raise ProjectPermissionDeniedError("Agent is inactive")

    readable_ns = select(AgentNamespacePermission.namespace_id).where(
        AgentNamespacePermission.agent_id == agent.id,
        AgentNamespacePermission.application_id == agent.application_id,
        AgentNamespacePermission.can_read.is_(True),
    )
    predicates = (
        Project.application_id == agent.application_id,
        Project.namespace_id.in_(readable_ns),
    )
    if namespace_ids is not None:
        if not namespace_ids:
            return [], 0
        predicates += (Project.namespace_id.in_(namespace_ids),)
    total = int((await db.scalar(select(func.count(Project.id)).where(*predicates))) or 0)
    rows = (
        await db.execute(
            select(Project, ProjectState.version)
            .join(ProjectState, ProjectState.project_id == Project.id)
            .where(*predicates)
            .order_by(Project.created_at.desc(), Project.id.desc())
            .limit(limit)
            .offset(offset)
        )
    ).all()
    return [serialize_project(p, state_version=v) for p, v in rows], total


async def get_project_for_agent(
    db: AsyncSession,
    *,
    agent: Agent,
    project_id: uuid.UUID,
) -> ProjectResponse:
    """Retrieve a single project authorized by `can_read` on its namespace."""
    project, namespace, state = await _get_project_and_namespace(
        db, agent=agent, project_id=project_id
    )
    await _authorize_project(db, agent=agent, namespace=namespace, operation="read")
    return serialize_project(project, state_version=state.version)


async def update_project_for_agent(
    db: AsyncSession,
    *,
    agent: Agent,
    project_id: uuid.UUID,
    payload: ProjectUpdateRequest,
) -> ProjectResponse:
    """Update project metadata (name/description/status) with `can_write`."""
    project, namespace, state = await _get_project_and_namespace(
        db, agent=agent, project_id=project_id
    )
    await _authorize_project(db, agent=agent, namespace=namespace, operation="write")

    changed: list[str] = []
    if "name" in payload.model_fields_set and payload.name is not None:
        project.name = payload.name
        namespace.name = payload.name
        changed.append("name")
    if "description" in payload.model_fields_set:
        project.description = payload.description
        namespace.description = payload.description
        changed.append("description")
    if "status" in payload.model_fields_set and payload.status is not None:
        project.status = payload.status
        changed.append("status")
    if "external_ref" in payload.model_fields_set:
        project.external_ref = payload.external_ref
        changed.append("external_ref")

    db.add(
        ProjectEvent(
            project_id=project.id,
            application_id=project.application_id,
            event_type="project_updated",
            actor_agent_id=agent.id,
            payload={"fields": changed},
        )
    )

    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise ProjectConflictError(
            "A project with this name already exists in this application"
        ) from exc

    await db.refresh(project)
    logger.info("Updated project_id=%s agent_id=%s fields=%s", project.id, agent.id, changed)
    return serialize_project(project, state_version=state.version)


async def get_state_for_agent(
    db: AsyncSession,
    *,
    agent: Agent,
    project_id: uuid.UUID,
) -> ProjectStateResponse:
    """Return the current structured project state (`can_read`)."""
    _project, namespace, state = await _get_project_and_namespace(
        db, agent=agent, project_id=project_id
    )
    await _authorize_project(db, agent=agent, namespace=namespace, operation="read")
    return serialize_state(state)


async def update_state_for_agent(
    db: AsyncSession,
    *,
    agent: Agent,
    project_id: uuid.UUID,
    payload: ProjectStateUpdateRequest,
) -> ProjectStateResponse:
    """Replace project state guarded by `expected_version` optimistic concurrency.

    The state row is locked `FOR UPDATE`, the version is verified, the new state is
    written, the version incremented, and a `state_updated` event appended — all in
    one transaction so state and history can never diverge.
    """
    _project, namespace, _state = await _get_project_and_namespace(
        db, agent=agent, project_id=project_id
    )
    await _authorize_project(db, agent=agent, namespace=namespace, operation="write")

    locked = await db.scalar(
        select(ProjectState)
        .where(ProjectState.project_id == project_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if locked is None:
        raise ProjectNotFoundError("Project not found")
    if locked.version != payload.expected_version:
        current_version = locked.version
        await db.rollback()
        raise ProjectStateConflictError(
            f"Project state version conflict: expected {payload.expected_version}, "
            f"current {current_version}"
        )

    locked.objective = payload.objective
    locked.technology_stack = list(payload.technology_stack)
    locked.decisions = [d.model_dump(mode="json") for d in payload.decisions]
    locked.completed_work = list(payload.completed_work)
    locked.work_in_progress = list(payload.work_in_progress)
    locked.outstanding_tasks = list(payload.outstanding_tasks)
    locked.blockers = list(payload.blockers)
    locked.next_actions = list(payload.next_actions)
    locked.version = locked.version + 1

    db.add(
        ProjectEvent(
            project_id=project_id,
            application_id=_project.application_id,
            event_type="state_updated",
            actor_agent_id=agent.id,
            payload={"version": locked.version},
        )
    )
    await db.commit()
    await db.refresh(locked)
    logger.info(
        "Updated project state project_id=%s agent_id=%s version=%s",
        project_id,
        agent.id,
        locked.version,
    )
    return serialize_state(locked)


async def list_events_for_agent(
    db: AsyncSession,
    *,
    agent: Agent,
    project_id: uuid.UUID,
    event_type: str | None,
    limit: int,
    offset: int,
) -> tuple[list[ProjectEventResponse], int]:
    """List append-only project events, most recent first (`can_read`)."""
    project, namespace, _state = await _get_project_and_namespace(
        db, agent=agent, project_id=project_id
    )
    await _authorize_project(db, agent=agent, namespace=namespace, operation="read")

    predicates = [
        ProjectEvent.project_id == project.id,
        ProjectEvent.application_id == agent.application_id,
    ]
    if event_type is not None:
        predicates.append(ProjectEvent.event_type == event_type)

    total = int((await db.scalar(select(func.count(ProjectEvent.id)).where(*predicates))) or 0)
    rows = (
        await db.scalars(
            select(ProjectEvent)
            .where(*predicates)
            .order_by(ProjectEvent.created_at.desc(), ProjectEvent.id.desc())
            .limit(limit)
            .offset(offset)
        )
    ).all()
    return [serialize_event(row) for row in rows], total


async def append_event_for_agent(
    db: AsyncSession,
    *,
    agent: Agent,
    project_id: uuid.UUID,
    payload: ProjectEventCreateRequest,
) -> ProjectEventResponse:
    """Append an agent-authored event to the project history (`can_write`)."""
    project, namespace, _state = await _get_project_and_namespace(
        db, agent=agent, project_id=project_id
    )
    await _authorize_project(db, agent=agent, namespace=namespace, operation="write")

    event_payload = dict(payload.payload)
    if payload.summary is not None:
        event_payload["summary"] = payload.summary

    event = ProjectEvent(
        project_id=project.id,
        application_id=project.application_id,
        event_type=payload.event_type,
        actor_agent_id=agent.id,
        payload=event_payload,
    )
    db.add(event)
    await db.commit()
    await db.refresh(event)
    logger.info(
        "Appended project event project_id=%s event_type=%s agent_id=%s",
        project.id,
        event.event_type,
        agent.id,
    )
    return serialize_event(event)


async def get_project_context_for_agent(
    db: AsyncSession,
    *,
    agent: Agent,
    project_id: uuid.UUID,
    recent_events_limit: int,
) -> ProjectContextResponse:
    """Return compact project context: state first, then only recent events.

    The full event history is never returned by default; callers page through
    `GET /v1/projects/{id}/events` when they need older entries.
    """
    project, namespace, state = await _get_project_and_namespace(
        db, agent=agent, project_id=project_id
    )
    await _authorize_project(db, agent=agent, namespace=namespace, operation="read")

    total_events = int(
        (
            await db.scalar(
                select(func.count(ProjectEvent.id)).where(
                    ProjectEvent.project_id == project.id,
                    ProjectEvent.application_id == agent.application_id,
                )
            )
        )
        or 0
    )
    recent_rows = (
        await db.scalars(
            select(ProjectEvent)
            .where(
                ProjectEvent.project_id == project.id,
                ProjectEvent.application_id == agent.application_id,
            )
            .order_by(ProjectEvent.created_at.desc(), ProjectEvent.id.desc())
            .limit(recent_events_limit)
        )
    ).all()

    return ProjectContextResponse(
        project=serialize_project(project, state_version=state.version),
        state=serialize_state(state),
        recent_events=[serialize_event(row) for row in recent_rows],
        total_events=total_events,
    )
