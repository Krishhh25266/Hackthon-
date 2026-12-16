"""Health endpoints (unversioned, used by load balancers and uptime checks)."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.core.config import Settings, get_settings
from app.schemas.common import HealthResponse, ReadinessResponse

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse, summary="Liveness check")
async def health(settings: Settings = Depends(get_settings)) -> HealthResponse:
    return HealthResponse(
        status="ok",
        service=settings.app_name,
        version=settings.app_version,
        environment=settings.app_env.value,
    )


@router.get("/health/ready", response_model=ReadinessResponse, summary="Configuration readiness")
async def readiness(settings: Settings = Depends(get_settings)) -> ReadinessResponse:
    """Reports which integrations are *configured* (booleans only, never values).

    This does not yet probe connectivity; live checks are added as each
    integration is implemented.
    """
    integrations = {k.value: v for k, v in settings.integration_status().items()}
    return ReadinessResponse(
        status="ready" if all(integrations.values()) else "degraded",
        integrations=integrations,
    )
