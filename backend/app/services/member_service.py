"""Company membership rules (mirrored by RLS policies and the last-owner trigger).

* admins manage viewers/analysts/admins; only owners grant, change or remove owners
* any member may leave
* a company always keeps at least one owner
"""

from __future__ import annotations

import uuid

from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CompanyAccess
from app.core.exceptions import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    db_error_sqlstate,
)
from app.db.models import MemberRole
from app.db.repositories.member_repository import MemberRepository
from app.schemas.member import MemberAdd, MemberOut


def _out(row) -> MemberOut:  # noqa: ANN001
    return MemberOut(
        user_id=row.user_id,
        role=row.role,
        email=row.email,
        full_name=row.full_name,
        created_at=row.created_at,
    )


class MemberService:
    def __init__(self, session: AsyncSession) -> None:
        self._repo = MemberRepository(session)

    def _require_manager(self, access: CompanyAccess, *roles: MemberRole) -> None:
        needed = MemberRole.OWNER if MemberRole.OWNER in roles else MemberRole.ADMIN
        if not access.role.at_least(needed):
            raise PermissionDeniedError(
                f"Only a company {needed.value} can do this.",
                details={"required_role": needed.value, "your_role": access.role.value},
            )

    async def _target_role(self, access: CompanyAccess, user_id: uuid.UUID) -> MemberRole:
        row = await self._repo.get(access.company_id, user_id)
        if row is None:
            raise NotFoundError("Member not found.")
        return row.role

    async def _ensure_not_last_owner(self, access: CompanyAccess) -> None:
        if await self._repo.count_owners(access.company_id) <= 1:
            raise ConflictError("A company must keep at least one owner.")

    async def list(self, access: CompanyAccess) -> list[MemberOut]:
        return [_out(r) for r in await self._repo.list(access.company_id)]

    async def add(self, access: CompanyAccess, data: MemberAdd) -> MemberOut:
        self._require_manager(access, data.role)
        try:
            await self._repo.add(access.company_id, data.user_id, data.role)
        except DBAPIError as exc:
            state = db_error_sqlstate(exc)
            if state == "23505":
                raise ConflictError("This user is already a member.") from None
            if state == "23503":
                raise NotFoundError("User not found.") from None
            raise
        row = await self._repo.get(access.company_id, data.user_id)
        return _out(row)

    async def change_role(
        self, access: CompanyAccess, user_id: uuid.UUID, role: MemberRole
    ) -> MemberOut:
        current = await self._target_role(access, user_id)
        self._require_manager(access, current, role)
        if current == MemberRole.OWNER and role != MemberRole.OWNER:
            await self._ensure_not_last_owner(access)
        await self._repo.set_role(access.company_id, user_id, role)
        return _out(await self._repo.get(access.company_id, user_id))

    async def remove(self, access: CompanyAccess, user_id: uuid.UUID) -> None:
        current = await self._target_role(access, user_id)
        if user_id != access.user.id:
            self._require_manager(access, current)
        if current == MemberRole.OWNER:
            await self._ensure_not_last_owner(access)
        await self._repo.remove(access.company_id, user_id)
