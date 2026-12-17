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


# scope="function": commit/rollback happens *before* the response is sent, so a
# client never sees 2xx for a write whose commit failed. FastAPI's default for
# yield dependencies ("request") would run the commit after the response.
# Always use this object (not a new Depends) so all users share one session.
TenantSession = Depends(get_tenant_session, scope="function")


@dataclass(frozen=True, slots=True)
class CompanyAccess:
    company_id: uuid.UUID
    user: CurrentUser
    role: MemberRole


async def authorize_company(
    session: AsyncSession,
    user: CurrentUser,
    company_id: uuid.UUID,
    min_role: MemberRole = MemberRole.VIEWER,
) -> CompanyAccess:
    """Check the user's membership in ``company_id``; the single authorization gate."""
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


def require_company_role(
    min_role: MemberRole = MemberRole.VIEWER,
) -> Callable[..., Coroutine[Any, Any, CompanyAccess]]:
    """Dependency for routes with ``{company_id}`` in the path."""

    async def dependency(
        company_id: uuid.UUID = Path(..., description="Company ID"),
        user: CurrentUser = Depends(get_current_user),
        session: AsyncSession = TenantSession,
    ) -> CompanyAccess:
        return await authorize_company(session, user, company_id, min_role)

    return dependency


def get_research_providers(request: Request, settings: Settings = Depends(get_settings)):  # noqa: ANN201
    """Research providers built once per app from settings (overridable in tests)."""
    from app.agents.research_agent import build_providers

    providers = getattr(request.app.state, "research_providers", None)
    if providers is None:
        providers = build_providers(settings)
        request.app.state.research_providers = providers
    return providers


def get_memory_provider(request: Request, settings: Settings = Depends(get_settings)):  # noqa: ANN201
    """The memory provider (Hindsight), built once per app; None when not configured.
    There is deliberately no mock fallback."""
    if not hasattr(request.app.state, "memory_provider"):
        request.app.state.memory_provider = build_memory_provider(settings)
    return request.app.state.memory_provider


def build_memory_provider(settings: Settings):  # noqa: ANN201
    if settings.hindsight_base_url is None:
        return None
    from app.integrations.hindsight_client import HindsightMemoryProvider

    key = settings.hindsight_api_key.get_secret_value() if settings.hindsight_api_key else None
    return HindsightMemoryProvider(
        settings.hindsight_base_url, key, timeout_seconds=settings.hindsight_timeout_seconds
    )


def get_llm_provider(request: Request, settings: Settings = Depends(get_settings)):  # noqa: ANN201
    """The structured-generation provider (OpenAI), built once per app; None when not
    configured. There is deliberately no mock fallback."""
    if not hasattr(request.app.state, "llm_provider"):
        request.app.state.llm_provider = build_llm_provider(settings)
    return request.app.state.llm_provider


def build_llm_provider(settings: Settings):  # noqa: ANN201
    if not (settings.openai_api_key and settings.openai_model):
        return None
    from app.integrations.openai_client import OpenAIProvider

    return OpenAIProvider(
        settings.openai_api_key.get_secret_value(),
        settings.openai_model,
        timeout_seconds=settings.analysis_llm_timeout_seconds,
    )
