from fastapi import APIRouter

from app.api.v1.apps import router as apps_router
from app.api.v1.auth import router as auth_router

v1_router = APIRouter(prefix="/v1")
v1_router.include_router(auth_router)
v1_router.include_router(apps_router)
