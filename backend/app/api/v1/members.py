from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CompanyAccess, TenantSession, require_company_role
from app.db.models import MemberRole
from app.schemas.common import ErrorResponse
from app.schemas.member import MemberAdd, MemberOut, MemberUpdate
from app.services.member_service import MemberService

router = APIRouter(prefix="/companies/{company_id}/members", tags=["members"])
_errors = {
    401: {"model": ErrorResponse},
    403: {"model": ErrorResponse},
    404: {"model": ErrorResponse},
    409: {"model": ErrorResponse},
}


@router.get("", response_model=list[MemberOut], responses=_errors)
async def list_members(
    access: CompanyAccess = Depends(require_company_role(MemberRole.VIEWER)),
    session: AsyncSession = TenantSession,
) -> list[MemberOut]:
    return await MemberService(session).list(access)


@router.post(
    "",
    response_model=MemberOut,
    status_code=status.HTTP_201_CREATED,
    responses=_errors,
    summary="Add an existing user to the company (admin)",
)
async def add_member(
    body: MemberAdd,
    access: CompanyAccess = Depends(require_company_role(MemberRole.ADMIN)),
    session: AsyncSession = TenantSession,
) -> MemberOut:
    return await MemberService(session).add(access, body)


@router.patch(
    "/{user_id}",
    response_model=MemberOut,
    responses=_errors,
    summary="Change a member's role (admin; owners for owner roles)",
)
async def change_member_role(
    user_id: uuid.UUID,
    body: MemberUpdate,
    access: CompanyAccess = Depends(require_company_role(MemberRole.ADMIN)),
    session: AsyncSession = TenantSession,
) -> MemberOut:
    return await MemberService(session).change_role(access, user_id, body.role)


@router.delete(
    "/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=_errors,
    summary="Remove a member (admin), or leave the company yourself",
)
async def remove_member(
    user_id: uuid.UUID,
    access: CompanyAccess = Depends(require_company_role(MemberRole.VIEWER)),
    session: AsyncSession = TenantSession,
) -> Response:
    await MemberService(session).remove(access, user_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
