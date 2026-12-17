from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Depends, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    CompanyAccess,
    TenantSession,
    get_database,
    get_memory_provider,
    require_company_role,
)
from app.core.config import Settings, get_settings
from app.core.security import CurrentUser, get_current_user
from app.db.database import Database
from app.db.models import Company, MemberRole
from app.integrations.memory.types import MemoryProvider
from app.memory.banks import bank_id_for
from app.schemas.common import ErrorResponse, Page, PageParams
from app.schemas.company import CompanyCreate, CompanyCreated, CompanyUpdate, CompanyWithRole
from app.services.company_service import CompanyService
from app.services.memory_service import delete_company_memory, provision_company_memory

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
    background: BackgroundTasks,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = TenantSession,
    db: Database = Depends(get_database),
    memory: MemoryProvider | None = Depends(get_memory_provider),
    settings: Settings = Depends(get_settings),
) -> CompanyCreated:
    company = await CompanyService(session).create(user, body)
    if memory is not None:  # after commit: create the bank and store the profile
        background.add_task(provision_company_memory, db, memory, settings, company.id)
    return company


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
    background: BackgroundTasks,
    access: CompanyAccess = Depends(require_company_role(MemberRole.OWNER)),
    session: AsyncSession = TenantSession,
    memory: MemoryProvider | None = Depends(get_memory_provider),
    settings: Settings = Depends(get_settings),
) -> Response:
    bank = await session.scalar(
        select(Company.memory_bank_id).where(Company.id == access.company_id)
    )
    await CompanyService(session).delete(access)
    # Only a bank this company verifiably owns is deleted.
    if memory is not None and bank == bank_id_for(
        settings.hindsight_bank_prefix, access.company_id
    ):
        background.add_task(delete_company_memory, memory, bank)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
