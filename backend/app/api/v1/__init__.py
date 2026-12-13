from fastapi import APIRouter

from app.api.v1.agents import app_agents_router
from app.api.v1.agents import router as agents_router
from app.api.v1.apps import router as apps_router
from app.api.v1.auth import router as auth_router
from app.api.v1.control import router as control_router
from app.api.v1.keys import agent_keys_router
from app.api.v1.keys import router as keys_router
from app.api.v1.mcp_integrations import app_router as app_mcp_integrations_router
from app.api.v1.mcp_integrations import router as mcp_integrations_router
from app.api.v1.memories import router as memories_router
from app.api.v1.namespaces import app_namespaces_router
from app.api.v1.namespaces import router as namespaces_router
from app.api.v1.projects import app_projects_router
from app.api.v1.projects import router as projects_router
from app.api.v1.session import router as session_router
from app.api.v1.subject_tokens import router as subject_tokens_router

v1_router = APIRouter(prefix="/v1")
v1_router.include_router(auth_router)
v1_router.include_router(control_router)
v1_router.include_router(apps_router)
v1_router.include_router(app_namespaces_router)
v1_router.include_router(namespaces_router)
v1_router.include_router(app_agents_router)
v1_router.include_router(agents_router)
v1_router.include_router(agent_keys_router)
v1_router.include_router(keys_router)
v1_router.include_router(memories_router)
v1_router.include_router(app_mcp_integrations_router)
v1_router.include_router(mcp_integrations_router)
v1_router.include_router(projects_router)
v1_router.include_router(app_projects_router)
v1_router.include_router(session_router)
v1_router.include_router(subject_tokens_router)
