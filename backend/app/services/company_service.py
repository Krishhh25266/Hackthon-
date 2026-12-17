"""Company onboarding and profile management."""

from __future__ import annotations

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CompanyAccess
from app.core.exceptions import NotFoundError
from app.core.security import CurrentUser
from app.db.models import Company, MemberRole
from app.db.repositories.company_repository import CompanyRepository
from app.db.repositories.competitor_repository import CompetitorRepository
from app.schemas.common import Page
from app.schemas.company import (
    CompanyCreate,
    CompanyCreated,
    CompanyOut,
    CompanyUpdate,
    CompanyWithRole,
)

logger = structlog.get_logger(__name__)


def _with_role(company: Company, role: MemberRole) -> CompanyWithRole:
    return CompanyWithRole(**CompanyOut.model_validate(company).model_dump(), my_role=role)


class CompanyService:
    def __init__(self, session: AsyncSession) -> None:
        self._companies = CompanyRepository(session)
        self._competitors = CompetitorRepository(session)

    async def create(self, user: CurrentUser, data: CompanyCreate) -> CompanyCreated:
        """Create the company (caller becomes owner) and any known competitors,
        atomically. The memory bank is provisioned afterwards, in the background."""
        values = data.model_dump(mode="json", exclude={"competitors"})
        company = await self._companies.create(values)
        competitors = await self._competitors.create_many(
            company.id, [c.model_dump(mode="json") for c in data.competitors]
        )
        logger.info("company_created", company_id=str(company.id), competitors=len(competitors))
        return CompanyCreated(
            **_with_role(company, MemberRole.OWNER).model_dump(),
            competitor_ids=[c.id for c in competitors],
        )

    async def list_for_user(
        self, user: CurrentUser, *, limit: int, offset: int
    ) -> Page[CompanyWithRole]:
        rows, total = await self._companies.list_for_user(user.id, limit=limit, offset=offset)
        return Page(
            items=[_with_role(c, r) for c, r in rows], total=total, limit=limit, offset=offset
        )

    async def get(self, access: CompanyAccess) -> CompanyWithRole:
        company = await self._companies.get(access.company_id)
        if company is None:  # pragma: no cover - membership implies visibility
            raise NotFoundError("Company not found.")
        return _with_role(company, access.role)

    async def update(self, access: CompanyAccess, data: CompanyUpdate) -> CompanyWithRole:
        values = data.model_dump(mode="json", exclude_unset=True)
        if not values:
            return await self.get(access)
        company = await self._companies.update(access.company_id, values)
        if company is None:
            raise NotFoundError("Company not found.")
        return _with_role(company, access.role)

    async def delete(self, access: CompanyAccess) -> None:
        if not await self._companies.delete(access.company_id):
            raise NotFoundError("Company not found.")
        logger.info("company_deleted", company_id=str(access.company_id))
