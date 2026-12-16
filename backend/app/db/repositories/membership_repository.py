"""Membership queries. Always called inside a tenant session, so RLS also applies."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Company, CompanyMember, MemberRole


@dataclass(frozen=True, slots=True)
class MembershipSummary:
    company_id: uuid.UUID
    company_name: str
    role: MemberRole


class MembershipRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_role(self, company_id: uuid.UUID, user_id: uuid.UUID) -> MemberRole | None:
        stmt = select(CompanyMember.role).where(
            CompanyMember.company_id == company_id, CompanyMember.user_id == user_id
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def list_for_user(self, user_id: uuid.UUID) -> list[MembershipSummary]:
        stmt = (
            select(CompanyMember.company_id, Company.name, CompanyMember.role)
            .join(Company, Company.id == CompanyMember.company_id)
            .where(CompanyMember.user_id == user_id)
            .order_by(Company.name)
        )
        rows = (await self._session.execute(stmt)).all()
        return [MembershipSummary(company_id=r[0], company_name=r[1], role=r[2]) for r in rows]
