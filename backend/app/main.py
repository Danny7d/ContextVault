from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.core.config import Settings, get_settings


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    active_settings = settings or get_settings()

    application = FastAPI(
        title=active_settings.APP_NAME,
        debug=active_settings.DEBUG,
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
    async def health_check() -> dict[str, str]:
        """Basic health-check endpoint."""
        return {"status": "ok"}

    return application


app = create_app()
