from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CompanyAccess, TenantSession, require_company_role
from app.db.models import MemberRole
from app.schemas.common import ErrorResponse, Page, PageParams
from app.schemas.metric import MetricBatchCreate, MetricOut
from app.services.metric_service import MetricService

router = APIRouter(prefix="/companies/{company_id}/metrics", tags=["business metrics"])
_errors = {
    401: {"model": ErrorResponse},
    403: {"model": ErrorResponse},
    404: {"model": ErrorResponse},
}


@router.post(
    "",
    response_model=list[MetricOut],
    status_code=status.HTTP_201_CREATED,
    responses=_errors,
    summary="Record business performance metrics (analyst)",
)
async def create_metrics(
    body: MetricBatchCreate,
    access: CompanyAccess = Depends(require_company_role(MemberRole.ANALYST)),
    session: AsyncSession = TenantSession,
) -> list[MetricOut]:
    return await MetricService(session).create_many(access, body)


@router.get("", response_model=Page[MetricOut], responses=_errors)
async def list_metrics(
    page: PageParams = Depends(),
    metric_name: str | None = Query(default=None, max_length=200),
    access: CompanyAccess = Depends(require_company_role(MemberRole.VIEWER)),
    session: AsyncSession = TenantSession,
) -> Page[MetricOut]:
    return await MetricService(session).list(
        access, metric_name=metric_name, limit=page.limit, offset=page.offset
    )


@router.delete(
    "/{metric_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=_errors,
    summary="Delete a metric (admin)",
)
async def delete_metric(
    metric_id: uuid.UUID,
    access: CompanyAccess = Depends(require_company_role(MemberRole.ADMIN)),
    session: AsyncSession = TenantSession,
) -> Response:
    await MetricService(session).delete(access, metric_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
