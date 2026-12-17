"""FastAPI application factory for the BusinessEdge AI backend."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.health import router as health_router
from app.api.v1.router import api_router
from app.core.config import Integration, Settings, get_settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging
from app.core.middleware import (
    BodySizeLimitMiddleware,
    RequestContextMiddleware,
    SecurityHeadersMiddleware,
)
from app.schemas.common import ErrorResponse

logger = structlog.get_logger(__name__)


async def _recover_interrupted_runs(app: FastAPI, settings: Settings) -> None:
    """Background runs don't survive a restart; mark abandoned ones as failed."""
    from app.agents.research_agent import fail_stale_runs
    from app.db.database import Database

    try:
        app.state.database = Database.from_settings(settings)
        count = await fail_stale_runs(
            app.state.database, older_than_minutes=settings.research_stale_run_minutes
        )
        if count:
            logger.warning("research_runs_recovered", count=count)
        from app.agents.analysis_agent import fail_stale_analyses

        count = await fail_stale_analyses(
            app.state.database, older_than_minutes=settings.analysis_stale_run_minutes
        )
        if count:
            logger.warning("analyses_recovered", count=count)
    except Exception as exc:  # never block startup on this
        logger.warning("research_run_recovery_skipped", error_type=type(exc).__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.log_json)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        logger.info(
            "startup",
            environment=settings.app_env.value,
            version=settings.app_version,
            integrations={k.value: v for k, v in settings.integration_status().items()},
        )
        if settings.integration_status()[Integration.DATABASE]:
            await _recover_interrupted_runs(app, settings)
        yield
        for name in ("memory_provider", "llm_provider"):
            provider = getattr(app.state, name, None)
            if provider is not None:
                await provider.close()
        database = getattr(app.state, "database", None)
        if database is not None:
            await database.dispose()
        logger.info("shutdown")

    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description="Competitive intelligence and business growth API.",
        debug=settings.app_debug,
        lifespan=lifespan,
        # Interactive docs are disabled in production.
        docs_url=None if settings.is_production else "/docs",
        redoc_url=None if settings.is_production else "/redoc",
        openapi_url=None if settings.is_production else "/openapi.json",
        responses={500: {"model": ErrorResponse}},
    )
    app.dependency_overrides[get_settings] = lambda: settings

    # Middleware order: last added runs first. CORS must wrap everything.
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=settings.max_request_body_bytes)
    app.add_middleware(SecurityHeadersMiddleware, hsts=settings.is_production)
    app.add_middleware(RequestContextMiddleware)
    if settings.cors_allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_allowed_origins,
            allow_credentials="*" not in settings.cors_allowed_origins,
            allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
            expose_headers=["X-Request-ID"],
        )

    register_exception_handlers(app)
    app.include_router(health_router)
    app.include_router(api_router, prefix=settings.api_v1_prefix)
    return app


app = create_app()
