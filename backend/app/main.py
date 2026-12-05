from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api import v1_router
from app.core.config import Settings, get_settings
from app.core.database import check_database_health, create_db_engine, create_session_factory


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    active_settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        engine = create_db_engine(
            active_settings.DATABASE_URL,
            echo=active_settings.DEBUG,
            pool_size=active_settings.DB_POOL_SIZE,
            max_overflow=active_settings.DB_MAX_OVERFLOW,
            connect_timeout=active_settings.DB_CONNECT_TIMEOUT_SECONDS,
        )
        application.state.db_engine = engine
        application.state.session_factory = create_session_factory(engine)
        try:
            yield
        finally:
            await engine.dispose()

    application = FastAPI(
        title=active_settings.APP_NAME,
        debug=active_settings.DEBUG,
        lifespan=lifespan,
    )
    application.state.settings = active_settings

    if active_settings.CORS_ORIGINS:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=active_settings.CORS_ORIGINS,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    @application.get("/health", tags=["health"])
    async def health_check(request: Request) -> JSONResponse:
        """Database-aware health-check endpoint."""
        db_ok = await check_database_health(
            request.app.state.db_engine,
            timeout_seconds=active_settings.DB_HEALTH_TIMEOUT_SECONDS,
        )
        if not db_ok:
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"status": "unhealthy", "database": "unavailable"},
            )
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={"status": "ok", "database": "ok"},
        )

    application.include_router(v1_router)

    return application


app = create_app()
