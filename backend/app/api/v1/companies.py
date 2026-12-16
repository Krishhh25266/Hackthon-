from __future__ import annotations

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CompanyAccess, TenantSession, require_company_role
from app.core.security import CurrentUser, get_current_user
from app.db.models import MemberRole
from app.schemas.common import ErrorResponse, Page, PageParams
from app.schemas.company import CompanyCreate, CompanyCreated, CompanyUpdate, CompanyWithRole
from app.services.company_service import CompanyService

router = APIRouter(prefix="/companies", tags=["companies"])
_errors = {
    401: {"model": ErrorResponse},
    403: {"model": ErrorResponse},
    404: {"model": ErrorResponse},
}


@router.post(
    "",
    response_model=CompanyCreated,
    status_code=status.HTTP_201_CREATED,
    summary="Onboard a company (the caller becomes its owner)",
    responses={401: {"model": ErrorResponse}},
)
async def create_company(
    body: CompanyCreate,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = TenantSession,
) -> CompanyCreated:
    return await CompanyService(session).create(user, body)


@router.get(
    "",
    response_model=Page[CompanyWithRole],
    summary="Companies you belong to",
    responses={401: {"model": ErrorResponse}},
)
async def list_companies(
    page: PageParams = Depends(),
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = TenantSession,
) -> Page[CompanyWithRole]:
    return await CompanyService(session).list_for_user(user, limit=page.limit, offset=page.offset)


@router.get("/{company_id}", response_model=CompanyWithRole, responses=_errors)
async def get_company(
    access: CompanyAccess = Depends(require_company_role(MemberRole.VIEWER)),
    session: AsyncSession = TenantSession,
) -> CompanyWithRole:
    return await CompanyService(session).get(access)


@router.patch(
    "/{company_id}",
    response_model=CompanyWithRole,
    responses=_errors,
    summary="Update the company profile (admin)",
)
async def update_company(
    body: CompanyUpdate,
    access: CompanyAccess = Depends(require_company_role(MemberRole.ADMIN)),
    session: AsyncSession = TenantSession,
) -> CompanyWithRole:
    return await CompanyService(session).update(access, body)


@router.delete(
    "/{company_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=_errors,
    summary="Delete the company and all its data (owner)",
)
async def delete_company(
    access: CompanyAccess = Depends(require_company_role(MemberRole.OWNER)),
    session: AsyncSession = TenantSession,
) -> Response:
    await CompanyService(session).delete(access)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
