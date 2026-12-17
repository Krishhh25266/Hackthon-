from __future__ import annotations

import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.research_agent import ResearchAgent, ResearchProviders, fail_stale_runs
from app.api.deps import (
    CompanyAccess,
    TenantSession,
    get_database,
    get_memory_provider,
    get_research_providers,
    require_company_role,
)
from app.core.config import Settings, get_settings
from app.core.security import CurrentUser, get_current_user
from app.db.database import Database
from app.db.models import MemberRole
from app.integrations.memory.types import MemoryProvider
from app.schemas.common import ErrorResponse, Page, PageParams
from app.schemas.research import EvidenceOut, ResearchRequest, ResearchRunOut
from app.services.research_service import ResearchService

router = APIRouter(tags=["research"])
_errors = {
    401: {"model": ErrorResponse},
    403: {"model": ErrorResponse},
    404: {"model": ErrorResponse},
}


@router.post(
    "/companies/{company_id}/research",
    response_model=ResearchRunOut,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start a research run (analyst). Runs in the background; poll GET /research/{id}.",
    responses={
        **_errors,
        409: {"model": ErrorResponse},
        422: {"model": ErrorResponse},
        429: {"model": ErrorResponse},
        503: {"model": ErrorResponse},
    },
)
async def start_research(
    body: ResearchRequest,
    background: BackgroundTasks,
    access: CompanyAccess = Depends(require_company_role(MemberRole.ANALYST)),
    session: AsyncSession = TenantSession,
    db: Database = Depends(get_database),
    providers: ResearchProviders = Depends(get_research_providers),
    memory: MemoryProvider | None = Depends(get_memory_provider),
    settings: Settings = Depends(get_settings),
) -> ResearchRunOut:
    await fail_stale_runs(
        db, older_than_minutes=settings.research_stale_run_minutes, company_id=access.company_id
    )
    run = await ResearchService(session).create_run(access, body, providers, settings, db)
    # Background tasks start after the response, i.e. after the run row is committed.
    background.add_task(ResearchAgent(db, providers, settings, memory).run, run.id, run.company_id)
    return run


@router.get(
    "/companies/{company_id}/research", response_model=Page[ResearchRunOut], responses=_errors
)
async def list_research_runs(
    page: PageParams = Depends(),
    access: CompanyAccess = Depends(require_company_role(MemberRole.VIEWER)),
    session: AsyncSession = TenantSession,
) -> Page[ResearchRunOut]:
    return await ResearchService(session).list_runs(access, limit=page.limit, offset=page.offset)


@router.get("/research/{research_run_id}", response_model=ResearchRunOut, responses=_errors)
async def get_research_run(
    research_run_id: uuid.UUID,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = TenantSession,
) -> ResearchRunOut:
    return await ResearchService(session).get_run(user, research_run_id)


@router.get(
    "/companies/{company_id}/evidence",
    response_model=Page[EvidenceOut],
    responses=_errors,
    summary="Collected evidence, with sources",
)
async def list_evidence(
    page: PageParams = Depends(),
    competitor_id: uuid.UUID | None = Query(default=None),
    own_company: bool = Query(default=False, description="Only evidence about the company"),
    category: str | None = Query(default=None, max_length=100),
    research_run_id: uuid.UUID | None = Query(default=None),
    min_confidence: float | None = Query(default=None, ge=0, le=1),
    access: CompanyAccess = Depends(require_company_role(MemberRole.VIEWER)),
    session: AsyncSession = TenantSession,
) -> Page[EvidenceOut]:
    return await ResearchService(session).list_evidence(
        access,
        competitor_id=competitor_id,
        own_company=own_company,
        category=category,
        research_run_id=research_run_id,
        min_confidence=min_confidence,
        limit=page.limit,
        offset=page.offset,
    )
