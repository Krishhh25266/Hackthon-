"""Execution tracking: decide on recommendations, track actions, record outcomes."""

from __future__ import annotations

import uuid
from itertools import groupby

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    CompanyAccess,
    TenantSession,
    get_database,
    get_memory_provider,
    require_company_role,
)
from app.core.config import Settings, get_settings
from app.core.security import CurrentUser, get_current_user
from app.db.database import Database
from app.db.models import ActionStatus, MemberRole
from app.integrations.memory.types import MemoryProvider
from app.schemas.common import ErrorResponse, Page, PageParams
from app.schemas.execution import (
    ActionCreate,
    ActionOut,
    ActionUpdate,
    ExecutionSummaryOut,
    OutcomeCreate,
    OutcomeOut,
    OutcomeUpdate,
    RecommendationEventOut,
    RecommendationStatusUpdate,
)
from app.schemas.intelligence import RecommendationOut
from app.services.execution_service import ExecutionService
from app.services.memory_service import retain_execution_memory

router = APIRouter(tags=["execution"])
_errors = {
    401: {"model": ErrorResponse},
    403: {"model": ErrorResponse},
    404: {"model": ErrorResponse},
}
_write_errors = {**_errors, 409: {"model": ErrorResponse}, 422: {"model": ErrorResponse}}


class _Memory:
    """Retains what the service recorded, after the request's transaction commits
    (background tasks run after the response, and the session commits before it)."""

    def __init__(
        self,
        background: BackgroundTasks,
        db: Database = Depends(get_database),
        memory: MemoryProvider | None = Depends(get_memory_provider),
        settings: Settings = Depends(get_settings),
    ) -> None:
        self._bg, self._db, self._memory, self._settings = background, db, memory, settings

    def schedule(self, service: ExecutionService) -> None:
        if self._memory is None:
            return
        key = lambda p: (p.company_id, p.category, p.entity_type, p.entity_id)  # noqa: E731
        for (company_id, category, entity_type, entity_id), group in groupby(
            service.pending_memory, key=key
        ):
            self._bg.add_task(
                retain_execution_memory,
                self._db,
                self._memory,
                self._settings,
                company_id,
                [p.item for p in group],
                category=category,
                entity_type=entity_type,
                entity_id=entity_id,
            )


# --- Recommendation lifecycle --------------------------------------------------------------


@router.patch(
    "/recommendations/{recommendation_id}",
    response_model=RecommendationOut,
    responses=_write_errors,
    summary="Change a recommendation's status (analyst). Rejection needs a note.",
)
async def update_recommendation_status(
    recommendation_id: uuid.UUID,
    body: RecommendationStatusUpdate,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = TenantSession,
    memory: _Memory = Depends(),
) -> RecommendationOut:
    service = ExecutionService(session)
    out = await service.transition(user, recommendation_id, body)
    memory.schedule(service)
    return out


@router.get(
    "/recommendations/{recommendation_id}/history",
    response_model=list[RecommendationEventOut],
    responses=_errors,
    summary="Status changes, oldest first",
)
async def recommendation_history(
    recommendation_id: uuid.UUID,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = TenantSession,
) -> list[RecommendationEventOut]:
    return await ExecutionService(session).history(user, recommendation_id)


# --- Actions -----------------------------------------------------------------------------


@router.post(
    "/recommendations/{recommendation_id}/actions",
    response_model=ActionOut,
    status_code=status.HTTP_201_CREATED,
    responses=_write_errors,
    summary="Plan an action for a recommendation (analyst)",
)
async def create_action(
    recommendation_id: uuid.UUID,
    body: ActionCreate,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = TenantSession,
) -> ActionOut:
    return await ExecutionService(session).create_action(user, recommendation_id, body)


@router.get("/companies/{company_id}/actions", response_model=Page[ActionOut], responses=_errors)
async def list_actions(
    page: PageParams = Depends(),
    status_: ActionStatus | None = Query(default=None, alias="status"),
    recommendation_id: uuid.UUID | None = Query(default=None),
    overdue: bool | None = Query(default=None),
    access: CompanyAccess = Depends(require_company_role(MemberRole.VIEWER)),
    session: AsyncSession = TenantSession,
) -> Page[ActionOut]:
    return await ExecutionService(session).list_actions(
        access,
        status=status_,
        recommendation_id=recommendation_id,
        overdue=overdue,
        limit=page.limit,
        offset=page.offset,
    )


@router.get("/actions/{action_id}", response_model=ActionOut, responses=_errors)
async def get_action(
    action_id: uuid.UUID,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = TenantSession,
) -> ActionOut:
    return await ExecutionService(session).get_action(user, action_id)


@router.patch(
    "/actions/{action_id}",
    response_model=ActionOut,
    responses=_write_errors,
    summary="Update an action or change its status (analyst)",
)
async def update_action(
    action_id: uuid.UUID,
    body: ActionUpdate,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = TenantSession,
    memory: _Memory = Depends(),
) -> ActionOut:
    service = ExecutionService(session)
    out = await service.update_action(user, action_id, body)
    memory.schedule(service)
    return out


@router.delete(
    "/actions/{action_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=_errors,
    summary="Delete an action (admin)",
)
async def delete_action(
    action_id: uuid.UUID,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = TenantSession,
) -> Response:
    await ExecutionService(session).delete_action(user, action_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- Outcomes ------------------------------------------------------------------------------


@router.post(
    "/companies/{company_id}/outcomes",
    response_model=OutcomeOut,
    status_code=status.HTTP_201_CREATED,
    responses=_write_errors,
    summary="Record a measured outcome (analyst). Values are immutable once recorded.",
)
async def create_outcome(
    body: OutcomeCreate,
    access: CompanyAccess = Depends(require_company_role(MemberRole.ANALYST)),
    session: AsyncSession = TenantSession,
    memory: _Memory = Depends(),
) -> OutcomeOut:
    service = ExecutionService(session)
    out = await service.create_outcome(access, body)
    memory.schedule(service)
    return out


@router.get("/companies/{company_id}/outcomes", response_model=Page[OutcomeOut], responses=_errors)
async def list_outcomes(
    page: PageParams = Depends(),
    recommendation_id: uuid.UUID | None = Query(default=None),
    action_id: uuid.UUID | None = Query(default=None),
    access: CompanyAccess = Depends(require_company_role(MemberRole.VIEWER)),
    session: AsyncSession = TenantSession,
) -> Page[OutcomeOut]:
    return await ExecutionService(session).list_outcomes(
        access,
        recommendation_id=recommendation_id,
        action_id=action_id,
        limit=page.limit,
        offset=page.offset,
    )


@router.get("/outcomes/{outcome_id}", response_model=OutcomeOut, responses=_errors)
async def get_outcome(
    outcome_id: uuid.UUID,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = TenantSession,
) -> OutcomeOut:
    return await ExecutionService(session).get_outcome(user, outcome_id)


@router.patch(
    "/outcomes/{outcome_id}",
    response_model=OutcomeOut,
    responses=_write_errors,
    summary="Revise attribution or notes (analyst); measured values cannot change",
)
async def update_outcome(
    outcome_id: uuid.UUID,
    body: OutcomeUpdate,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = TenantSession,
) -> OutcomeOut:
    return await ExecutionService(session).update_outcome(user, outcome_id, body)


@router.delete(
    "/outcomes/{outcome_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=_errors,
    summary="Delete an outcome recorded in error (admin)",
)
async def delete_outcome(
    outcome_id: uuid.UUID,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = TenantSession,
) -> Response:
    await ExecutionService(session).delete_outcome(user, outcome_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/companies/{company_id}/execution-summary",
    response_model=ExecutionSummaryOut,
    responses=_errors,
)
async def execution_summary(
    access: CompanyAccess = Depends(require_company_role(MemberRole.VIEWER)),
    session: AsyncSession = TenantSession,
) -> ExecutionSummaryOut:
    return await ExecutionService(session).summary(access)
