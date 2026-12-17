from __future__ import annotations

import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.analysis_agent import AnalysisAgent, fail_stale_analyses
from app.api.deps import (
    CompanyAccess,
    TenantSession,
    authorize_company,
    get_database,
    get_llm_provider,
    get_memory_provider,
    require_company_role,
)
from app.core.config import Settings, get_settings
from app.core.exceptions import NotFoundError
from app.core.security import CurrentUser, get_current_user
from app.db.database import Database
from app.db.models import MemberRole, RecommendationStatus
from app.integrations.llm.types import LLMProvider
from app.integrations.memory.types import MemoryProvider
from app.schemas.common import ErrorResponse, Page, PageParams
from app.schemas.intelligence import (
    AnalysisOut,
    AnalysisRequest,
    AnalysisSummaryOut,
    BenchmarksOut,
    RecommendationOut,
)
from app.services.intelligence_service import IntelligenceService

router = APIRouter(tags=["intelligence"])
_errors = {
    401: {"model": ErrorResponse},
    403: {"model": ErrorResponse},
    404: {"model": ErrorResponse},
}


async def _access_by(
    session: AsyncSession, user: CurrentUser, company_id: uuid.UUID | None, what: str
) -> CompanyAccess:
    if company_id is None:
        raise NotFoundError(f"{what} not found.")
    try:
        return await authorize_company(session, user, company_id, MemberRole.VIEWER)
    except NotFoundError:
        raise NotFoundError(f"{what} not found.") from None


@router.post(
    "/companies/{company_id}/analyses",
    response_model=AnalysisSummaryOut,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start benchmarking, gap analysis and strategy (analyst). Poll GET /analyses/{id}.",
    responses={
        **_errors,
        409: {"model": ErrorResponse},
        422: {"model": ErrorResponse},
        429: {"model": ErrorResponse},
        503: {"model": ErrorResponse},
    },
)
async def start_analysis(
    body: AnalysisRequest,
    background: BackgroundTasks,
    access: CompanyAccess = Depends(require_company_role(MemberRole.ANALYST)),
    session: AsyncSession = TenantSession,
    db: Database = Depends(get_database),
    llm: LLMProvider | None = Depends(get_llm_provider),
    memory: MemoryProvider | None = Depends(get_memory_provider),
    settings: Settings = Depends(get_settings),
) -> AnalysisSummaryOut:
    await fail_stale_analyses(
        db, older_than_minutes=settings.analysis_stale_run_minutes, company_id=access.company_id
    )
    analysis = await IntelligenceService(session).create_analysis(access, body, llm, db, settings)
    assert llm is not None  # noqa: S101  (create_analysis refuses without one)
    background.add_task(
        AnalysisAgent(db, llm, settings, memory).run, analysis.id, access.company_id
    )
    return analysis


@router.get(
    "/companies/{company_id}/analyses",
    response_model=Page[AnalysisSummaryOut],
    responses=_errors,
)
async def list_analyses(
    page: PageParams = Depends(),
    access: CompanyAccess = Depends(require_company_role(MemberRole.VIEWER)),
    session: AsyncSession = TenantSession,
) -> Page[AnalysisSummaryOut]:
    return await IntelligenceService(session).list_analyses(
        access, limit=page.limit, offset=page.offset
    )


@router.get("/analyses/{analysis_id}", response_model=AnalysisOut, responses=_errors)
async def get_analysis(
    analysis_id: uuid.UUID,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = TenantSession,
) -> AnalysisOut:
    service = IntelligenceService(session)
    access = await _access_by(
        session, user, await service.company_of_analysis(analysis_id), "Analysis"
    )
    return await service.get_analysis(access, analysis_id)


@router.get(
    "/companies/{company_id}/recommendations",
    response_model=Page[RecommendationOut],
    responses=_errors,
    summary="Recommendations, highest priority first",
)
async def list_recommendations(
    page: PageParams = Depends(),
    status_: RecommendationStatus | None = Query(default=None, alias="status"),
    gap_analysis_id: uuid.UUID | None = Query(default=None),
    access: CompanyAccess = Depends(require_company_role(MemberRole.VIEWER)),
    session: AsyncSession = TenantSession,
) -> Page[RecommendationOut]:
    return await IntelligenceService(session).list_recommendations(
        access,
        status=status_,
        gap_analysis_id=gap_analysis_id,
        limit=page.limit,
        offset=page.offset,
    )


@router.get(
    "/recommendations/{recommendation_id}", response_model=RecommendationOut, responses=_errors
)
async def get_recommendation(
    recommendation_id: uuid.UUID,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = TenantSession,
) -> RecommendationOut:
    service = IntelligenceService(session)
    access = await _access_by(
        session, user, await service.company_of_recommendation(recommendation_id), "Recommendation"
    )
    return await service.get_recommendation(access, recommendation_id)


@router.get(
    "/companies/{company_id}/benchmarks",
    response_model=BenchmarksOut,
    responses=_errors,
    summary="Competitor benchmark matrix (latest values, with evidence)",
)
async def benchmarks(
    research_run_id: uuid.UUID | None = Query(default=None),
    access: CompanyAccess = Depends(require_company_role(MemberRole.VIEWER)),
    session: AsyncSession = TenantSession,
) -> BenchmarksOut:
    return await IntelligenceService(session).benchmarks(access, research_run_id)
