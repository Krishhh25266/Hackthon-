"""Competitor management. Competitors always belong to exactly one company."""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CompanyAccess, authorize_company
from app.core.exceptions import NotFoundError
from app.core.security import CurrentUser
from app.db.models import Competitor, CompetitorRelationship, MemberRole
from app.db.repositories.competitor_repository import CompetitorRepository
from app.schemas.common import Page
from app.schemas.competitor import CompetitorCreate, CompetitorOut, CompetitorUpdate


class CompetitorService:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._repo = CompetitorRepository(session)

    async def resolve(
        self, user: CurrentUser, competitor_id: uuid.UUID, min_role: MemberRole
    ) -> tuple[Competitor, CompanyAccess]:
        """For /competitors/{id} routes: find the owning company, then authorize.
        Unknown and inaccessible competitors are indistinguishable (404)."""
        competitor = await self._repo.get(competitor_id)
        if competitor is None:
            raise NotFoundError("Competitor not found.")
        try:
            access = await authorize_company(self._session, user, competitor.company_id, min_role)
        except NotFoundError:
            raise NotFoundError("Competitor not found.") from None
        return competitor, access

    async def create(self, access: CompanyAccess, data: CompetitorCreate) -> CompetitorOut:
        [row] = await self._repo.create_many(access.company_id, [data.model_dump(mode="json")])
        return CompetitorOut.model_validate(row)

    async def list(
        self,
        access: CompanyAccess,
        *,
        relationship_type: CompetitorRelationship | None,
        limit: int,
        offset: int,
    ) -> Page[CompetitorOut]:
        items, total = await self._repo.list(
            access.company_id, relationship_type=relationship_type, limit=limit, offset=offset
        )
        return Page(
            items=[CompetitorOut.model_validate(c) for c in items],
            total=total,
            limit=limit,
            offset=offset,
        )

    async def update(
        self, user: CurrentUser, competitor_id: uuid.UUID, data: CompetitorUpdate
    ) -> CompetitorOut:
        competitor, access = await self.resolve(user, competitor_id, MemberRole.ANALYST)
        values = data.model_dump(mode="json", exclude_unset=True)
        if not values:
            return CompetitorOut.model_validate(competitor)
        updated = await self._repo.update(access.company_id, competitor_id, values)
        if updated is None:
            raise NotFoundError("Competitor not found.")
        return CompetitorOut.model_validate(updated)

    async def delete(self, user: CurrentUser, competitor_id: uuid.UUID) -> None:
        _, access = await self.resolve(user, competitor_id, MemberRole.ADMIN)
        if not await self._repo.delete(access.company_id, competitor_id):
            raise NotFoundError("Competitor not found.")
