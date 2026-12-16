from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_tenant_session
from app.core.security import CurrentUser, get_current_user
from app.db.repositories.membership_repository import MembershipRepository
from app.schemas.auth import MembershipOut, MeResponse
from app.schemas.common import ErrorResponse

router = APIRouter(tags=["auth"])


@router.get(
    "/me",
    response_model=MeResponse,
    summary="The authenticated user and their company memberships",
    responses={401: {"model": ErrorResponse}},
)
async def get_me(
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_tenant_session),
) -> MeResponse:
    memberships = await MembershipRepository(session).list_for_user(user.id)
    return MeResponse(
        id=user.id,
        email=user.email,
        memberships=[
            MembershipOut(company_id=m.company_id, company_name=m.company_name, role=m.role)
            for m in memberships
        ],
    )
