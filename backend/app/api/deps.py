"""Shared FastAPI dependencies: database sessions and company authorization.

Never trust a company_id from the client: ``require_company_role`` checks the
authenticated user's membership before any company-scoped handler runs.
Non-members get 404 (not 403) so company IDs cannot be probed for existence.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Callable, Coroutine
from dataclasses import dataclass
from typing import Any

import structlog
from fastapi import Depends, Path, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.exceptions import NotFoundError, PermissionDeniedError
from app.core.security import CurrentUser, get_current_user
from app.db.database import Database
from app.db.models import MemberRole
from app.db.repositories.membership_repository import MembershipRepository


def get_database(request: Request, settings: Settings = Depends(get_settings)) -> Database:
    db = getattr(request.app.state, "database", None)
    if db is None:
        db = Database.from_settings(settings)  # raises ConfigurationError if unset
        request.app.state.database = db
    return db


async def get_tenant_session(
    user: CurrentUser = Depends(get_current_user),
    db: Database = Depends(get_database),
) -> AsyncIterator[AsyncSession]:
    """One RLS-scoped transaction per request; committed when the handler succeeds."""
    async with db.tenant_session(user) as session:
        yield session


@dataclass(frozen=True, slots=True)
class CompanyAccess:
    company_id: uuid.UUID
    user: CurrentUser
    role: MemberRole


def require_company_role(
    min_role: MemberRole = MemberRole.VIEWER,
) -> Callable[..., Coroutine[Any, Any, CompanyAccess]]:
    async def dependency(
        company_id: uuid.UUID = Path(..., description="Company ID"),
        user: CurrentUser = Depends(get_current_user),
        session: AsyncSession = Depends(get_tenant_session),
    ) -> CompanyAccess:
        role = await MembershipRepository(session).get_role(company_id, user.id)
        if role is None:
            raise NotFoundError("Company not found.")
        if not role.at_least(min_role):
            raise PermissionDeniedError(
                f"This action requires the '{min_role.value}' role or higher.",
                details={"required_role": min_role.value, "your_role": role.value},
            )
        structlog.contextvars.bind_contextvars(company_id=str(company_id))
        return CompanyAccess(company_id=company_id, user=user, role=role)

    return dependency
