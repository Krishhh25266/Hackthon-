from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CompanyAccess, TenantSession, require_company_role
from app.core.security import CurrentUser, get_current_user
from app.db.models import CompetitorRelationship, MemberRole
from app.schemas.common import ErrorResponse, Page, PageParams
from app.schemas.competitor import CompetitorCreate, CompetitorOut, CompetitorUpdate
from app.services.competitor_service import CompetitorService

router = APIRouter(tags=["competitors"])
_errors = {
    401: {"model": ErrorResponse},
    403: {"model": ErrorResponse},
    404: {"model": ErrorResponse},
}


@router.post(
    "/companies/{company_id}/competitors",
    response_model=CompetitorOut,
    status_code=status.HTTP_201_CREATED,
    responses=_errors,
    summary="Add a competitor (analyst)",
)
async def create_competitor(
    body: CompetitorCreate,
    access: CompanyAccess = Depends(require_company_role(MemberRole.ANALYST)),
    session: AsyncSession = TenantSession,
) -> CompetitorOut:
    return await CompetitorService(session).create(access, body)


@router.get(
    "/companies/{company_id}/competitors", response_model=Page[CompetitorOut], responses=_errors
)
async def list_competitors(
    page: PageParams = Depends(),
    relationship_type: CompetitorRelationship | None = Query(default=None),
    access: CompanyAccess = Depends(require_company_role(MemberRole.VIEWER)),
    session: AsyncSession = TenantSession,
) -> Page[CompetitorOut]:
    return await CompetitorService(session).list(
        access, relationship_type=relationship_type, limit=page.limit, offset=page.offset
    )


@router.get("/competitors/{competitor_id}", response_model=CompetitorOut, responses=_errors)
async def get_competitor(
    competitor_id: uuid.UUID,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = TenantSession,
) -> CompetitorOut:
    competitor, _ = await CompetitorService(session).resolve(user, competitor_id, MemberRole.VIEWER)
    return CompetitorOut.model_validate(competitor)


@router.patch(
    "/competitors/{competitor_id}",
    response_model=CompetitorOut,
    responses=_errors,
    summary="Update a competitor (analyst)",
)
async def update_competitor(
    competitor_id: uuid.UUID,
    body: CompetitorUpdate,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = TenantSession,
) -> CompetitorOut:
    return await CompetitorService(session).update(user, competitor_id, body)


@router.delete(
    "/competitors/{competitor_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=_errors,
    summary="Delete a competitor and its evidence (admin)",
)
async def delete_competitor(
    competitor_id: uuid.UUID,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = TenantSession,
) -> Response:
    await CompetitorService(session).delete(user, competitor_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
