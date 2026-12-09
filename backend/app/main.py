import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from urllib.parse import urlparse

import httpx
from fastapi import FastAPI, HTTPException, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from mcp.server.transport_security import TransportSecuritySettings

from app.api import v1_router
from app.core.config import Settings, get_settings
from app.core.database import check_database_health, create_db_engine, create_session_factory
from app.mcp.tools import build_mcp_server
from app.services.machine_auth_service import record_api_usage_log
from app.services.mcp_identity import (
    MCP_RESOURCE_METADATA_PATH,
    ExternalJwtVerifier,
    McpIdentityMiddleware,
    PinnedPublicHttpsTransport,
    list_resource_metadata,
)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    active_settings = settings or get_settings()
    mcp_server = build_mcp_server()

    public_mcp = active_settings.MCP_PUBLIC_URL
    parsed_mcp = urlparse(public_mcp) if public_mcp else None
    if parsed_mcp is not None:
        allowed_hosts = [parsed_mcp.netloc]
        allowed_origins = list(active_settings.CORS_ORIGINS)
        allowed_origins.append(f"{parsed_mcp.scheme}://{parsed_mcp.netloc}")
    else:
        allowed_hosts = ["localhost:*", "127.0.0.1:*", "[::1]:*"]
        allowed_origins = list(active_settings.CORS_ORIGINS)
    if active_settings.ENVIRONMENT in {"development", "test"}:
        allowed_hosts.extend(["testserver", "testserver:*"])
        allowed_origins.extend(["http://testserver", "http://localhost:*"])

    mcp_http_app = mcp_server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        max_request_body_size=1024 * 1024,
        session_idle_timeout=60,
        max_sessions=1000,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=allowed_hosts,
            allowed_origins=allowed_origins,
        ),
        host=parsed_mcp.hostname if parsed_mcp else "127.0.0.1",
    )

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
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(5.0, connect=3.0),
                follow_redirects=False,
                transport=PinnedPublicHttpsTransport(
                    limits=httpx.Limits(max_connections=10, max_keepalive_connections=5)
                ),
            ) as identity_http_client:
                application.state.mcp_jwt_verifier = ExternalJwtVerifier(identity_http_client)
                manager_started = asyncio.Event()
                manager_stop = asyncio.Event()

                async def run_session_manager() -> None:
                    async with mcp_server.session_manager.run():
                        manager_started.set()
                        await manager_stop.wait()

                manager_task = asyncio.create_task(run_session_manager())
                started_waiter = asyncio.create_task(manager_started.wait())
                done, _pending = await asyncio.wait(
                    {manager_task, started_waiter},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if manager_task in done:
                    started_waiter.cancel()
                    await manager_task
                    raise RuntimeError("MCP session manager stopped before startup completed")
                await started_waiter
                try:
                    yield
                finally:
                    manager_stop.set()
                    await manager_task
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
    application.add_middleware(McpIdentityMiddleware, fastapi_app=application)

    @application.get(MCP_RESOURCE_METADATA_PATH, include_in_schema=False)
    async def mcp_resource_metadata(request: Request) -> dict[str, object]:
        try:
            async with request.app.state.session_factory() as db:
                return await list_resource_metadata(db, active_settings)
        except RuntimeError as exc:
            raise HTTPException(
                status_code=503,
                detail="MCP authentication is not configured",
            ) from exc

    application.mount("/", mcp_http_app)

    return application


app = create_app()
