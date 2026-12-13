import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
from alembic.config import Config
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from alembic import command
from app.core.config import Settings, get_settings
from app.core.database import create_db_engine, create_session_factory
from app.main import create_app
from app.models.agent import Agent, AgentNamespacePermission, Namespace
from app.models.project import Project, ProjectEvent, ProjectState
from app.schemas.project import ProjectCreateRequest
from app.services.project_service import ProjectConflictError, create_project_for_agent
from tests.conftest import (
    ensure_isolated_test_database_exists,
    get_isolated_test_database_url,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def test_db_url() -> str:
    url = get_isolated_test_database_url(get_settings().DATABASE_URL)
    ensure_isolated_test_database_exists(url)

    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    cfg.attributes["configure_logger"] = False
    command.upgrade(cfg, "head")
    return url


@asynccontextmanager
async def _test_env(
    test_db_url: str,
) -> AsyncIterator[tuple[httpx.AsyncClient, AsyncSession, Settings]]:
    """Isolated FastAPI app and PostgreSQL session for project-context tests."""
    assert test_db_url.endswith("_test")

    sync_engine = create_engine(test_db_url, isolation_level="AUTOCOMMIT")
    try:
        with sync_engine.connect() as conn:
            conn.execute(text("TRUNCATE TABLE users CASCADE"))
    finally:
        sync_engine.dispose()

    settings = Settings(
        _env_file=None,
        DATABASE_URL=test_db_url,
        ENVIRONMENT="test",
        CORS_ORIGINS=["http://localhost:3000"],
        API_KEY_PEPPER="projects-test-pepper-at-least-32-chars",
        JWT_SECRET_KEY="projects-test-jwt-secret-at-least-32-chars!!",
        AGENT_RATE_LIMIT_ENABLED=True,
        AGENT_RATE_LIMIT_REQUESTS_PER_MINUTE=500,
    )
    application = create_app(settings)

    db_engine = create_db_engine(test_db_url)
    session_factory = create_session_factory(db_engine)

    async with application.router.lifespan_context(application):
        transport = httpx.ASGITransport(app=application)
        async with (
            httpx.AsyncClient(transport=transport, base_url="http://testserver") as client,
            session_factory() as db_session,
        ):
            yield client, db_session, settings

    await db_engine.dispose()


@pytest.fixture
async def env(
    test_db_url: str,
) -> AsyncIterator[tuple[httpx.AsyncClient, AsyncSession, Settings]]:
    async with _test_env(test_db_url) as bundle:
        yield bundle


async def _setup_agent(
    client: httpx.AsyncClient,
    settings: Settings,
    *,
    email: str,
) -> dict:
    """Register a user with one app, one agent, and one API key (no pre-granted namespaces)."""
    reg = await client.post(
        "/v1/auth/register",
        json={"email": email, "password": "StrongPassword123!"},
    )
    assert reg.status_code == 201, reg.text
    csrf = reg.json()["csrf_token"]
    headers = {settings.CSRF_HEADER_NAME: csrf}

    app_data = (await client.post("/v1/apps", headers=headers, json={"name": "Proj App"})).json()
    agent = (
        await client.post(
            f"/v1/apps/{app_data['id']}/agents",
            headers=headers,
            json={"name": "builder-agent"},
        )
    ).json()
    key_resp = await client.post(
        f"/v1/agents/{agent['id']}/keys",
        headers=headers,
        json={"name": "builder-key"},
    )
    assert key_resp.status_code == 201, key_resp.text
    key_data = key_resp.json()

    return {
        "csrf": csrf,
        "app": app_data,
        "agent": agent,
        "api_key": key_data["api_key"],
        "api_key_id": key_data["id"],
    }


def _machine(api_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"}


async def _grant(
    client: httpx.AsyncClient,
    settings: Settings,
    tenant: dict,
    namespace_id: str,
    perms: dict,
) -> httpx.Response:
    return await client.put(
        f"/v1/agents/{tenant['agent']['id']}/namespaces/{namespace_id}/permissions",
        headers={settings.CSRF_HEADER_NAME: tenant["csrf"]},
        json=perms,
    )


async def _create_project(
    client: httpx.AsyncClient,
    api_key: str,
    *,
    name: str = "Checkout Refactor",
    **extra,
) -> httpx.Response:
    return await client.post(
        "/v1/projects",
        headers=_machine(api_key),
        json={"name": name, **extra},
    )


def _state_payload(*, version: int, **overrides) -> dict:
    payload = {
        "objective": "Ship the new checkout flow",
        "technology_stack": ["python", "fastapi", "postgres"],
        "decisions": [{"title": "Use project-scoped state", "details": "Structured JSONB"}],
        "completed_work": ["Scaffolded API"],
        "work_in_progress": ["State endpoint"],
        "outstanding_tasks": ["Write tests"],
        "blockers": ["Waiting on design tokens"],
        "next_actions": ["Implement context endpoint"],
        "expected_version": version,
    }
    payload.update(overrides)
    return payload


async def test_project_lifecycle_state_versioning_and_events(
    env: tuple[httpx.AsyncClient, AsyncSession, Settings],
) -> None:
    client, _db, settings = env
    tenant = await _setup_agent(client, settings, email="life@example.com")
    api_key = tenant["api_key"]

    created = await _create_project(client, api_key, description="Q1 initiative")
    assert created.status_code == 201, created.text
    project = created.json()
    assert project["name"] == "Checkout Refactor"
    assert project["status"] == "active"
    assert project["application_id"] == tenant["app"]["id"]
    assert project["namespace_id"]
    assert project["state_version"] == 1

    # The dedicated namespace was created transactionally and is visible to the owner.
    namespaces = await client.get(
        f"/v1/apps/{tenant['app']['id']}/namespaces",
        headers={settings.CSRF_HEADER_NAME: tenant["csrf"]},
    )
    assert namespaces.status_code == 200, namespaces.text
    ns_slugs = {ns["slug"] for ns in namespaces.json()["items"]}
    assert "project-checkout-refactor" in ns_slugs

    pid = project["id"]
    got = await client.get(f"/v1/projects/{pid}", headers=_machine(api_key))
    assert got.status_code == 200
    assert got.json()["id"] == pid

    # Initial state is empty at version 1.
    state = await client.get(f"/v1/projects/{pid}/state", headers=_machine(api_key))
    assert state.status_code == 200
    assert state.json()["version"] == 1
    assert state.json()["outstanding_tasks"] == []

    # Creation grants the creator read/write but does not grant delete.
    permission = await _db.scalar(
        select(AgentNamespacePermission).where(
            AgentNamespacePermission.agent_id == uuid.UUID(tenant["agent"]["id"]),
            AgentNamespacePermission.namespace_id == uuid.UUID(project["namespace_id"]),
        )
    )
    assert permission is not None
    assert permission.can_read is True
    assert permission.can_write is True
    assert permission.can_delete is False

    # State update requires the current version.
    stale = await client.put(
        f"/v1/projects/{pid}/state",
        headers=_machine(api_key),
        json=_state_payload(version=99),
    )
    assert stale.status_code == 409

    updated = await client.put(
        f"/v1/projects/{pid}/state",
        headers=_machine(api_key),
        json=_state_payload(version=1),
    )
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert body["version"] == 2
    assert body["objective"] == "Ship the new checkout flow"
    assert body["decisions"][0]["title"] == "Use project-scoped state"
    assert body["blockers"] == ["Waiting on design tokens"]

    # The stale-version failure above appended no event (transactional consistency).
    events = await client.get(f"/v1/projects/{pid}/events", headers=_machine(api_key))
    assert events.status_code == 200
    event_types = [e["event_type"] for e in events.json()["items"]]
    assert event_types.count("state_updated") == 1
    assert "project_created" in event_types

    second = await client.put(
        f"/v1/projects/{pid}/state",
        headers=_machine(api_key),
        json=_state_payload(version=2, outstanding_tasks=["Write tests", "Deploy"]),
    )
    assert second.status_code == 200
    assert second.json()["version"] == 3
    assert second.json()["outstanding_tasks"] == ["Write tests", "Deploy"]

    # Project metadata update.
    patched = await client.patch(
        f"/v1/projects/{pid}",
        headers=_machine(api_key),
        json={"status": "on_hold", "description": "Paused pending review"},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["status"] == "on_hold"
    assert patched.json()["state_version"] == 3

    # Missing expected_version is rejected.
    missing_version = await client.put(
        f"/v1/projects/{pid}/state",
        headers=_machine(api_key),
        json={"objective": "no version"},
    )
    assert missing_version.status_code == 422


async def test_project_list_pagination_and_duplicate_name(
    env: tuple[httpx.AsyncClient, AsyncSession, Settings],
) -> None:
    client, _db, settings = env
    tenant = await _setup_agent(client, settings, email="list@example.com")
    api_key = tenant["api_key"]

    p1 = (await _create_project(client, api_key, name="Alpha")).json()
    p2 = (await _create_project(client, api_key, name="Beta")).json()
    for pid_ns in (p1["namespace_id"], p2["namespace_id"]):
        grant = await _grant(
            client,
            settings,
            tenant,
            pid_ns,
            {"can_read": True, "can_write": True, "can_delete": False},
        )
        assert grant.status_code == 200

    listing = await client.get("/v1/projects", headers=_machine(api_key))
    assert listing.status_code == 200
    assert listing.json()["total"] == 2

    page = await client.get("/v1/projects?limit=1&offset=0", headers=_machine(api_key))
    assert page.status_code == 200
    assert len(page.json()["items"]) == 1
    assert page.json()["has_more"] is True

    # Duplicate project name inside the same application conflicts.
    dup = await _create_project(client, api_key, name="Alpha")
    assert dup.status_code == 409

    # A different application may reuse the name.
    other = await _setup_agent(client, settings, email="list2@example.com")
    other_proj = await _create_project(client, other["api_key"], name="Alpha")
    assert other_proj.status_code == 201


async def test_application_isolation_and_unauthorized_access(
    env: tuple[httpx.AsyncClient, AsyncSession, Settings],
) -> None:
    client, _db, settings = env
    owner = await _setup_agent(client, settings, email="owner@example.com")

    project = (await _create_project(client, owner["api_key"], name="Secret Project")).json()
    pid = project["id"]
    ns_id = project["namespace_id"]

    # Grant the owner full access before registering the outsider (each register
    # replaces the session cookie, which would invalidate the owner's CSRF token).
    assert (
        await _grant(
            client,
            settings,
            owner,
            ns_id,
            {"can_read": True, "can_write": True, "can_delete": True},
        )
    ).status_code == 200

    outsider = await _setup_agent(client, settings, email="outsider@example.com")

    # The outsider's agent belongs to a different application: uniform 404s.
    for method, url, kwargs in (
        ("get", f"/v1/projects/{pid}", {}),
        ("get", f"/v1/projects/{pid}/state", {}),
        ("get", f"/v1/projects/{pid}/events", {}),
        ("get", f"/v1/projects/{pid}/context", {}),
        ("patch", f"/v1/projects/{pid}", {"json": {"name": "hijack"}}),
        ("put", f"/v1/projects/{pid}/state", {"json": _state_payload(version=1)}),
        ("post", f"/v1/projects/{pid}/events", {"json": {"event_type": "note_added"}}),
    ):
        resp = await getattr(client, method)(url, headers=_machine(outsider["api_key"]), **kwargs)
        assert resp.status_code == 404, (method, url, resp.status_code, resp.text)

    # Outsider cannot even list the project.
    listing = await client.get("/v1/projects", headers=_machine(outsider["api_key"]))
    assert listing.status_code == 200
    assert listing.json()["total"] == 0

    # Unauthenticated requests are rejected.
    assert (await client.get("/v1/projects")).status_code == 401
    assert (await client.post("/v1/projects", json={"name": "x"})).status_code == 401


async def test_namespace_permission_enforcement_and_revocation(
    env: tuple[httpx.AsyncClient, AsyncSession, Settings],
) -> None:
    client, _db, settings = env
    tenant = await _setup_agent(client, settings, email="perms@example.com")
    api_key = tenant["api_key"]

    project = (await _create_project(client, api_key, name="Perm Project")).json()
    pid = project["id"]
    ns_id = project["namespace_id"]

    # The creator is immediately authorized, while another same-application agent
    # without an explicit grant remains denied.
    listing = await client.get("/v1/projects", headers=_machine(api_key))
    assert listing.json()["total"] == 1
    assert (await client.get(f"/v1/projects/{pid}", headers=_machine(api_key))).status_code == 200
    assert (
        await client.get(f"/v1/projects/{pid}/state", headers=_machine(api_key))
    ).status_code == 200

    agent_resp = await client.post(
        f"/v1/apps/{tenant['app']['id']}/agents",
        headers={settings.CSRF_HEADER_NAME: tenant["csrf"]},
        json={"name": "ungranted-agent"},
    )
    assert agent_resp.status_code == 201, agent_resp.text
    key_resp = await client.post(
        f"/v1/agents/{agent_resp.json()['id']}/keys",
        headers={settings.CSRF_HEADER_NAME: tenant["csrf"]},
        json={"name": "ungranted-key"},
    )
    assert key_resp.status_code == 201, key_resp.text
    ungranted_key = key_resp.json()["api_key"]
    for suffix in ("", "/state", "/events", "/context"):
        resp = await client.get(f"/v1/projects/{pid}{suffix}", headers=_machine(ungranted_key))
        assert resp.status_code == 403, (suffix, resp.status_code)
    denied_update = await client.put(
        f"/v1/projects/{pid}/state",
        headers=_machine(ungranted_key),
        json=_state_payload(version=1),
    )
    assert denied_update.status_code == 403

    # Read-only grant: reads succeed, all writes denied.
    assert (
        await _grant(client, settings, tenant, ns_id, {"can_read": True, "can_write": False})
    ).status_code == 200
    assert (await client.get(f"/v1/projects/{pid}", headers=_machine(api_key))).status_code == 200
    assert (
        await client.get(f"/v1/projects/{pid}/state", headers=_machine(api_key))
    ).status_code == 200
    for method, url, kwargs in (
        ("put", f"/v1/projects/{pid}/state", {"json": _state_payload(version=1)}),
        ("patch", f"/v1/projects/{pid}", {"json": {"status": "completed"}}),
        ("post", f"/v1/projects/{pid}/events", {"json": {"event_type": "note_added"}}),
    ):
        resp = await getattr(client, method)(url, headers=_machine(api_key), **kwargs)
        assert resp.status_code == 403, (method, url, resp.status_code)

    # Upgrade to write: mutations now succeed.
    assert (
        await _grant(client, settings, tenant, ns_id, {"can_read": True, "can_write": True})
    ).status_code == 200
    assert (
        await client.put(
            f"/v1/projects/{pid}/state",
            headers=_machine(api_key),
            json=_state_payload(version=1),
        )
    ).status_code == 200
    assert (
        await client.post(
            f"/v1/projects/{pid}/events",
            headers=_machine(api_key),
            json={"event_type": "task_started", "payload": {"task": "tests"}},
        )
    ).status_code == 201

    # Immediate revocation: the same requests are denied on the next call.
    assert (
        await _grant(client, settings, tenant, ns_id, {"can_read": False, "can_write": False})
    ).status_code == 200
    for suffix in ("", "/state", "/events", "/context"):
        resp = await client.get(f"/v1/projects/{pid}{suffix}", headers=_machine(api_key))
        assert resp.status_code == 403, (suffix, resp.status_code)
    assert (
        await client.put(
            f"/v1/projects/{pid}/state",
            headers=_machine(api_key),
            json=_state_payload(version=2),
        )
    ).status_code == 403
    listing = await client.get("/v1/projects", headers=_machine(api_key))
    assert listing.json()["total"] == 0


async def test_project_events_append_only_history_and_context(
    env: tuple[httpx.AsyncClient, AsyncSession, Settings],
) -> None:
    client, _db, settings = env
    tenant = await _setup_agent(client, settings, email="events@example.com")
    api_key = tenant["api_key"]

    project = (await _create_project(client, api_key, name="Event Project")).json()
    pid = project["id"]
    assert (
        await _grant(
            client,
            settings,
            tenant,
            project["namespace_id"],
            {"can_read": True, "can_write": True},
        )
    ).status_code == 200

    # Agent-authored events carry the actor agent id and structured payload.
    for i in range(12):
        resp = await client.post(
            f"/v1/projects/{pid}/events",
            headers=_machine(api_key),
            json={
                "event_type": "note_added",
                "payload": {"note": f"note-{i}"},
                "summary": f"Note {i}",
            },
        )
        assert resp.status_code == 201, resp.text
        assert resp.json()["actor_agent_id"] == tenant["agent"]["id"]
        assert resp.json()["payload"]["summary"] == f"Note {i}"

    # System event types cannot be forged by agents.
    forged = await client.post(
        f"/v1/projects/{pid}/events",
        headers=_machine(api_key),
        json={"event_type": "state_updated"},
    )
    assert forged.status_code == 422
    bogus = await client.post(
        f"/v1/projects/{pid}/events",
        headers=_machine(api_key),
        json={"event_type": "made_up_type"},
    )
    assert bogus.status_code == 422

    # Events are ordered newest-first and paginate.
    page1 = await client.get(f"/v1/projects/{pid}/events?limit=5", headers=_machine(api_key))
    assert page1.status_code == 200
    data = page1.json()
    assert len(data["items"]) == 5
    assert data["has_more"] is True
    assert data["total"] == 13  # project_created + 12 notes
    timestamps = [item["created_at"] for item in data["items"]]
    assert timestamps == sorted(timestamps, reverse=True)

    page2 = await client.get(
        f"/v1/projects/{pid}/events?limit=5&offset=12", headers=_machine(api_key)
    )
    assert page2.json()["items"][0]["event_type"] == "project_created"

    # event_type filter.
    filtered = await client.get(
        f"/v1/projects/{pid}/events?event_type=project_created",
        headers=_machine(api_key),
    )
    assert filtered.json()["total"] == 1

    # Context returns state + only the requested recent events, never the full history.
    context = await client.get(
        f"/v1/projects/{pid}/context?events_limit=4", headers=_machine(api_key)
    )
    assert context.status_code == 200, context.text
    ctx = context.json()
    assert ctx["project"]["id"] == pid
    assert ctx["state"]["version"] == 1
    assert len(ctx["recent_events"]) == 4
    assert ctx["total_events"] == 13
    assert all(e["event_type"] == "note_added" for e in ctx["recent_events"])

    too_many = await client.get(
        f"/v1/projects/{pid}/context?events_limit=51", headers=_machine(api_key)
    )
    assert too_many.status_code == 422

    # There is no endpoint to mutate or delete individual events (append-only).
    event_id = page1.json()["items"][0]["id"]
    assert (
        await client.delete(f"/v1/projects/{pid}/events/{event_id}", headers=_machine(api_key))
    ).status_code in (404, 405)
    assert (
        await client.patch(
            f"/v1/projects/{pid}/events/{event_id}",
            headers=_machine(api_key),
            json={"payload": {}},
        )
    ).status_code in (404, 405)


async def test_project_creation_rolls_back_all_records_on_commit_failure(
    env: tuple[httpx.AsyncClient, AsyncSession, Settings],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, db, settings = env
    tenant = await _setup_agent(client, settings, email="rollback@example.com")
    agent = await db.get(Agent, uuid.UUID(tenant["agent"]["id"]))
    assert agent is not None
    agent_id = agent.id
    application_id = agent.application_id

    async def fail_commit() -> None:
        raise IntegrityError("forced commit failure", {}, RuntimeError("test failure"))

    monkeypatch.setattr(db, "commit", fail_commit)
    with pytest.raises(ProjectConflictError):
        await create_project_for_agent(
            db,
            agent=agent,
            payload=ProjectCreateRequest(name="Atomic Rollback Project"),
        )
    monkeypatch.undo()

    assert (
        await db.scalar(
            select(func.count())
            .select_from(Namespace)
            .where(
                Namespace.application_id == application_id,
                Namespace.name == "Atomic Rollback Project",
            )
        )
        == 0
    )
    assert (
        await db.scalar(
            select(func.count())
            .select_from(Project)
            .where(
                Project.application_id == application_id,
                Project.name == "Atomic Rollback Project",
            )
        )
        == 0
    )
    assert (
        await db.scalar(
            select(func.count())
            .select_from(ProjectState)
            .join(Project, ProjectState.project_id == Project.id)
            .where(Project.name == "Atomic Rollback Project")
        )
        == 0
    )
    assert (
        await db.scalar(
            select(func.count())
            .select_from(ProjectEvent)
            .join(Project, ProjectEvent.project_id == Project.id)
            .where(Project.name == "Atomic Rollback Project")
        )
        == 0
    )
    assert (
        await db.scalar(
            select(func.count())
            .select_from(AgentNamespacePermission)
            .where(
                AgentNamespacePermission.agent_id == agent_id,
                AgentNamespacePermission.application_id == application_id,
            )
        )
        == 0
    )


async def test_event_application_id_must_match_project(
    env: tuple[httpx.AsyncClient, AsyncSession, Settings],
) -> None:
    client, db, settings = env
    tenant = await _setup_agent(client, settings, email="event-fk@example.com")
    created = await _create_project(client, tenant["api_key"], name="FK Project")
    assert created.status_code == 201, created.text
    project_id = uuid.UUID(created.json()["id"])

    db.add(
        ProjectEvent(
            project_id=project_id,
            application_id=uuid.uuid4(),
            event_type="note_added",
            payload={"note": "must not be inserted"},
        )
    )
    with pytest.raises(IntegrityError):
        await db.flush()
    await db.rollback()


async def test_owner_project_endpoints_list_create_and_permission_flow(
    env: tuple[httpx.AsyncClient, AsyncSession, Settings],
) -> None:
    """Owner control-plane project endpoints: list, create, and agent access grants."""
    client, db, settings = env
    tenant = await _setup_agent(client, settings, email="owner-projects@example.com")
    app_id = tenant["app"]["id"]
    csrf_headers = {settings.CSRF_HEADER_NAME: tenant["csrf"]}

    empty = await client.get(f"/v1/apps/{app_id}/projects")
    assert empty.status_code == 200, empty.text
    assert empty.json()["total"] == 0

    created = await client.post(
        f"/v1/apps/{app_id}/projects",
        headers=csrf_headers,
        json={
            "name": "Owner Created Project",
            "description": "created from the control plane",
        },
    )
    assert created.status_code == 201, created.text
    project = created.json()
    assert project["name"] == "Owner Created Project"
    namespace_id = project["namespace_id"]

    listed = await client.get(f"/v1/apps/{app_id}/projects")
    assert listed.status_code == 200, listed.text
    assert listed.json()["total"] == 1
    assert listed.json()["items"][0]["id"] == project["id"]

    # Owner creation grants no agent access automatically.
    agent_view = await client.get("/v1/projects", headers=_machine(tenant["api_key"]))
    assert agent_view.status_code == 200, agent_view.text
    assert agent_view.json()["total"] == 0

    # Granting the project's namespace makes it visible to the agent.
    grant = await _grant(
        client,
        settings,
        tenant,
        namespace_id,
        {"can_read": True, "can_write": True, "can_delete": False},
    )
    assert grant.status_code == 200, grant.text
    agent_view = await client.get("/v1/projects", headers=_machine(tenant["api_key"]))
    assert agent_view.json()["total"] == 1
    assert agent_view.json()["items"][0]["id"] == project["id"]

    # Duplicate project names in the same application conflict.
    duplicate = await client.post(
        f"/v1/apps/{app_id}/projects",
        headers=csrf_headers,
        json={"name": "Owner Created Project"},
    )
    assert duplicate.status_code == 409, duplicate.text


async def test_owner_project_endpoints_require_ownership_and_csrf(
    env: tuple[httpx.AsyncClient, AsyncSession, Settings],
) -> None:
    client, db, settings = env
    owner = await _setup_agent(client, settings, email="owner-a@example.com")
    other = await _setup_agent(client, settings, email="owner-b@example.com")
    app_id = owner["app"]["id"]

    # A different owner cannot see or create projects in this application.
    other_headers = {settings.CSRF_HEADER_NAME: other["csrf"]}
    foreign_list = await client.get(f"/v1/apps/{app_id}/projects")
    assert foreign_list.status_code == 404, foreign_list.text
    foreign_create = await client.post(
        f"/v1/apps/{app_id}/projects",
        headers=other_headers,
        json={"name": "Not Allowed"},
    )
    assert foreign_create.status_code == 404, foreign_create.text

    # Mutations require the CSRF header.
    no_csrf = await client.post(
        f"/v1/apps/{app_id}/projects",
        json={"name": "No CSRF"},
    )
    assert no_csrf.status_code in (401, 403), no_csrf.text
