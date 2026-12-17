from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Company, CompanyMember, MemberRole


class CompanyRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def create(self, values: dict[str, Any]) -> Company:
        # created_by defaults to auth.uid() in the database; the owner membership
        # is added by the on_company_created trigger.
        return (await self._s.scalars(insert(Company).values(**values).returning(Company))).one()

    async def get(self, company_id: uuid.UUID) -> Company | None:
        return await self._s.get(Company, company_id)

    async def list_for_user(
        self, user_id: uuid.UUID, *, limit: int, offset: int
    ) -> tuple[Sequence[tuple[Company, MemberRole]], int]:
        base = (
            select(Company, CompanyMember.role)
            .join(CompanyMember, CompanyMember.company_id == Company.id)
            .where(CompanyMember.user_id == user_id)
        )
        total = await self._s.scalar(select(func.count()).select_from(base.subquery()))
        rows = (
            await self._s.execute(
                base.order_by(Company.name, Company.id).limit(limit).offset(offset)
            )
        ).all()
        return [(r[0], r[1]) for r in rows], int(total or 0)

    async def update(self, company_id: uuid.UUID, values: dict[str, Any]) -> Company | None:
        stmt = update(Company).where(Company.id == company_id).values(**values).returning(Company)
        return (await self._s.scalars(stmt)).one_or_none()

    async def delete(self, company_id: uuid.UUID) -> bool:
        result = await self._s.execute(delete(Company).where(Company.id == company_id))
        return bool(result.rowcount)  # type: ignore[attr-defined]
