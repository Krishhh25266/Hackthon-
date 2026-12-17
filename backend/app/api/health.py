"""Health endpoints (unversioned, used by load balancers and uptime checks)."""

from __future__ import annotations

import asyncio

import structlog
from fastapi import APIRouter, Depends, Request, Response

from app.core.config import Integration, Settings, get_settings
from app.schemas.common import ErrorResponse, HealthResponse, ReadinessResponse

router = APIRouter(tags=["health"])
logger = structlog.get_logger(__name__)
PROBE_TIMEOUT_SECONDS = 3


@router.get("/health", response_model=HealthResponse, summary="Liveness check")
async def health(settings: Settings = Depends(get_settings)) -> HealthResponse:
    """Process is up. Deliberately touches no dependency, so a database outage does not
    get healthy instances restarted."""
    return HealthResponse(
        status="ok",
        service=settings.app_name,
        version=settings.app_version,
        environment=settings.app_env.value,
    )


@router.get(
    "/health/ready",
    response_model=ReadinessResponse,
    summary="Readiness: can this instance serve requests?",
    responses={503: {"model": ReadinessResponse}, 500: {"model": ErrorResponse}},
)
async def readiness(
    request: Request, response: Response, settings: Settings = Depends(get_settings)
) -> ReadinessResponse:
    """503 ("unavailable") when the database does not answer, its login role cannot
    switch into the authenticated/service roles, migrations are missing, or a core integration
    (Supabase Auth, database, and memory in production) is not configured; 200
    "degraded" when only optional integrations (AI, research providers) are missing.
    Reports booleans and check results only, never configuration values."""
    integrations = {k.value: v for k, v in settings.integration_status().items()}
    checks: dict[str, str] = {"database": "not_configured"}
    if integrations[Integration.DATABASE]:
        from app.api.deps import get_database

        db = get_database(request, settings)
        for name, probe in (
            ("database", db.ping),
            ("database_roles", db.check_roles),
            ("database_schema", db.check_schema),
        ):
            try:
                async with asyncio.timeout(PROBE_TIMEOUT_SECONDS):
                    checks[name] = "ok" if await probe() else "failed"
            except Exception as exc:
                logger.warning("readiness_check_failed", check=name, error_type=type(exc).__name__)
                checks[name] = "failed"
            if checks[name] != "ok":
                break  # later checks depend on this one
    core = [Integration.SUPABASE, Integration.DATABASE]
    if settings.is_production:
        core.append(Integration.HINDSIGHT)
    if any(v != "ok" for v in checks.values()) or not all(integrations[c] for c in core):
        status = "unavailable"
        response.status_code = 503
    else:
        status = "ready" if all(integrations.values()) else "degraded"
    return ReadinessResponse(status=status, integrations=integrations, checks=checks)
