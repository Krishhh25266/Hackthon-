from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import Row, delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import CompanyMember, MemberRole, Profile


class MemberRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    def _roster(self, company_id: uuid.UUID):  # noqa: ANN202
        return (
            select(
                CompanyMember.user_id,
                CompanyMember.role,
                Profile.email,
                Profile.full_name,
                CompanyMember.created_at,
            )
            .outerjoin(Profile, Profile.id == CompanyMember.user_id)
            .where(CompanyMember.company_id == company_id)
        )

    async def list(self, company_id: uuid.UUID) -> Sequence[Row]:
        stmt = self._roster(company_id).order_by(CompanyMember.created_at, CompanyMember.user_id)
        return (await self._s.execute(stmt)).all()

    async def get(self, company_id: uuid.UUID, user_id: uuid.UUID) -> Row | None:
        stmt = self._roster(company_id).where(CompanyMember.user_id == user_id)
        return (await self._s.execute(stmt)).one_or_none()

    async def count_owners(self, company_id: uuid.UUID) -> int:
        stmt = select(func.count()).where(
            CompanyMember.company_id == company_id, CompanyMember.role == MemberRole.OWNER
        )
        return int(await self._s.scalar(stmt) or 0)

    async def add(self, company_id: uuid.UUID, user_id: uuid.UUID, role: MemberRole) -> None:
        await self._s.execute(
            insert(CompanyMember).values(company_id=company_id, user_id=user_id, role=role)
        )

    async def set_role(self, company_id: uuid.UUID, user_id: uuid.UUID, role: MemberRole) -> bool:
        result = await self._s.execute(
            update(CompanyMember)
            .where(CompanyMember.company_id == company_id, CompanyMember.user_id == user_id)
            .values(role=role)
        )
        return bool(result.rowcount)  # type: ignore[attr-defined]

    async def remove(self, company_id: uuid.UUID, user_id: uuid.UUID) -> bool:
        result = await self._s.execute(
            delete(CompanyMember).where(
                CompanyMember.company_id == company_id, CompanyMember.user_id == user_id
            )
        )
        return bool(result.rowcount)  # type: ignore[attr-defined]
