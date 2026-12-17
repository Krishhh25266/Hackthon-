from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Competitor, CompetitorRelationship


class CompetitorRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def create_many(
        self, company_id: uuid.UUID, rows: list[dict[str, Any]]
    ) -> list[Competitor]:
        if not rows:
            return []
        stmt = insert(Competitor).returning(Competitor)
        result = await self._s.scalars(stmt, [{**r, "company_id": company_id} for r in rows])
        return list(result.all())

    async def get(self, competitor_id: uuid.UUID) -> Competitor | None:
        """Unscoped lookup used to resolve which company owns a competitor.
        Rows of companies the user cannot access are hidden by RLS."""
        return await self._s.get(Competitor, competitor_id)

    async def list(
        self,
        company_id: uuid.UUID,
        *,
        relationship_type: CompetitorRelationship | None,
        limit: int,
        offset: int,
    ) -> tuple[Sequence[Competitor], int]:
        cond = [Competitor.company_id == company_id]
        if relationship_type is not None:
            cond.append(Competitor.relationship_type == relationship_type)
        total = await self._s.scalar(select(func.count()).select_from(Competitor).where(*cond))
        items = (
            await self._s.scalars(
                select(Competitor)
                .where(*cond)
                .order_by(Competitor.created_at, Competitor.id)
                .limit(limit)
                .offset(offset)
            )
        ).all()
        return items, int(total or 0)

    async def update(
        self, company_id: uuid.UUID, competitor_id: uuid.UUID, values: dict[str, Any]
    ) -> Competitor | None:
        stmt = (
            update(Competitor)
            .where(Competitor.id == competitor_id, Competitor.company_id == company_id)
            .values(**values)
            .returning(Competitor)
        )
        return (await self._s.scalars(stmt)).one_or_none()

    async def delete(self, company_id: uuid.UUID, competitor_id: uuid.UUID) -> bool:
        result = await self._s.execute(
            delete(Competitor).where(
                Competitor.id == competitor_id, Competitor.company_id == company_id
            )
        )
        return bool(result.rowcount)  # type: ignore[attr-defined]
