import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api import v1_router
from app.core.config import Settings, get_settings
from app.core.database import check_database_health, create_db_engine, create_session_factory
from app.services.machine_auth_service import record_api_usage_log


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

    @application.middleware("http")
    async def machine_usage_logging_and_rate_limit_headers(
        request: Request,
        call_next,
    ) -> Response:
        start_ns = time.perf_counter_ns()
        response_status = status.HTTP_500_INTERNAL_SERVER_ERROR
        response: Response | None = None
        try:
            response = await call_next(request)
            response_status = response.status_code

            rate_limit = getattr(request.state, "rate_limit_status", None)
            if rate_limit is not None:
                response.headers.setdefault("X-RateLimit-Limit", str(rate_limit.limit))
                response.headers.setdefault("X-RateLimit-Remaining", str(rate_limit.remaining))
                response.headers.setdefault("X-RateLimit-Reset", str(rate_limit.reset_epoch))
                if response.status_code == status.HTTP_429_TOO_MANY_REQUESTS:
                    response.headers.setdefault("Retry-After", str(rate_limit.retry_after_seconds))

            return response
        finally:
            agent_ctx = getattr(request.state, "agent_auth_context", None)
            session_factory = getattr(request.app.state, "session_factory", None)
            if agent_ctx is not None and session_factory is not None:
                latency_ms = max(0, (time.perf_counter_ns() - start_ns) // 1_000_000)
                await record_api_usage_log(
                    session_factory,
                    application_id=agent_ctx.application_id,
                    agent_id=agent_ctx.agent_id,
                    api_key_id=agent_ctx.api_key_id,
                    method=request.method,
                    path=request.url.path,
                    status_code=response_status,
                    latency_ms=latency_ms,
                )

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
