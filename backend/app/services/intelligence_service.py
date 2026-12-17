from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import func, insert, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CompanyAccess
from app.core.config import Settings
from app.core.exceptions import (
    ConfigurationError,
    ConflictError,
    NotFoundError,
    RateLimitedError,
    UnprocessableError,
    db_error_sqlstate,
)
from app.db.database import Database
from app.db.models import (
    Competitor,
    CompetitorSnapshot,
    Evidence,
    GapAnalysis,
    Recommendation,
    RecommendationStatus,
    ResearchRun,
    RunStatus,
)
from app.integrations.llm.types import LLMProvider
from app.intelligence.prompts import DIMENSIONS
from app.schemas.common import Page
from app.schemas.intelligence import (
    AnalysisOut,
    AnalysisRequest,
    AnalysisSummaryOut,
    BenchmarkCell,
    BenchmarkRow,
    BenchmarksOut,
    RecommendationOut,
)

logger = structlog.get_logger(__name__)
USABLE_RUNS = (RunStatus.COMPLETED, RunStatus.PARTIALLY_COMPLETED)


def require_llm(llm: LLMProvider | None) -> LLMProvider:
    if llm is None:
        raise ConfigurationError(
            "AI analysis is not configured (set OPENAI_API_KEY and OPENAI_MODEL).",
            details={"integration": "openai"},
        )
    return llm


class IntelligenceService:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    # --- Analyses -----------------------------------------------------------------------

    async def create_analysis(
        self,
        access: CompanyAccess,
        req: AnalysisRequest,
        llm: LLMProvider | None,
        db: Database,
        settings: Settings,
    ) -> AnalysisSummaryOut:
        require_llm(llm)
        run = await self._resolve_run(access.company_id, req.research_run_id)
        evidence = await self._s.scalar(
            select(func.count())
            .select_from(Evidence)
            .where(Evidence.company_id == access.company_id, Evidence.research_run_id == run.id)
        )
        if not evidence:
            raise UnprocessableError(
                "That research run produced no evidence to analyze.",
                details={"research_run_id": str(run.id)},
            )
        since = datetime.now(UTC) - timedelta(days=1)
        recent = await self._s.scalar(
            select(func.count())
            .select_from(GapAnalysis)
            .where(GapAnalysis.company_id == access.company_id, GapAnalysis.created_at >= since)
        )
        limit = settings.analysis_max_runs_per_day
        if (recent or 0) >= limit:
            raise RateLimitedError(
                f"Analysis is limited to {limit} runs per company per day.",
                details={"limit": limit, "window": "24h"},
            )
        # Analysis rows are written by the backend only (no client insert privilege);
        # the caller's analyst role was checked by the route.
        try:
            async with db.service_session() as svc:
                row = (
                    await svc.scalars(
                        insert(GapAnalysis)
                        .values(
                            company_id=access.company_id,
                            research_run_id=run.id,
                            status=RunStatus.QUEUED,
                            framework={"max_recommendations": req.max_recommendations},
                            requested_by=access.user.id,
                        )
                        .returning(GapAnalysis)
                    )
                ).one()
                out = AnalysisSummaryOut.model_validate(row)
        except DBAPIError as exc:
            if db_error_sqlstate(exc) == "23505":  # gap_analyses_one_active_per_company
                raise ConflictError(
                    "An analysis is already in progress for this company."
                ) from None
            raise
        logger.info("analysis_queued", gap_analysis_id=str(out.id), company_id=str(out.company_id))
        return out

    async def _resolve_run(self, company_id: uuid.UUID, run_id: uuid.UUID | None) -> ResearchRun:
        stmt = select(ResearchRun).where(ResearchRun.company_id == company_id)
        if run_id is not None:
            run = await self._s.scalar(stmt.where(ResearchRun.id == run_id))
            if run is None:
                raise UnprocessableError(
                    "Research run not found for this company.",
                    details={"research_run_id": str(run_id)},
                )
            if run.status not in USABLE_RUNS:
                raise UnprocessableError(
                    f"Research run is {run.status.value}; only completed runs can be analyzed.",
                    details={"research_run_id": str(run_id)},
                )
            return run
        run = await self._s.scalar(
            stmt.where(ResearchRun.status.in_(USABLE_RUNS))
            .order_by(ResearchRun.completed_at.desc().nulls_last(), ResearchRun.created_at.desc())
            .limit(1)
        )
        if run is None:
            raise UnprocessableError("No completed research yet: run research first.")
        return run

    async def list_analyses(
        self, access: CompanyAccess, *, limit: int, offset: int
    ) -> Page[AnalysisSummaryOut]:
        where = GapAnalysis.company_id == access.company_id
        total = await self._s.scalar(select(func.count()).select_from(GapAnalysis).where(where))
        rows = (
            await self._s.scalars(
                select(GapAnalysis)
                .where(where)
                .order_by(GapAnalysis.created_at.desc(), GapAnalysis.id)
                .limit(limit)
                .offset(offset)
            )
        ).all()
        return Page(
            items=[AnalysisSummaryOut.model_validate(r) for r in rows],
            total=total or 0,
            limit=limit,
            offset=offset,
        )

    async def company_of_analysis(self, analysis_id: uuid.UUID) -> uuid.UUID | None:
        # RLS: only visible to members, so a foreign ID reads as missing.
        return await self._s.scalar(
            select(GapAnalysis.company_id).where(GapAnalysis.id == analysis_id)
        )

    async def get_analysis(self, access: CompanyAccess, analysis_id: uuid.UUID) -> AnalysisOut:
        row = await self._s.scalar(
            select(GapAnalysis).where(
                GapAnalysis.id == analysis_id, GapAnalysis.company_id == access.company_id
            )
        )
        if row is None:
            raise NotFoundError("Analysis not found.")
        return AnalysisOut.model_validate(row)

    # --- Recommendations ----------------------------------------------------------------

    async def list_recommendations(
        self,
        access: CompanyAccess,
        *,
        status: RecommendationStatus | None,
        gap_analysis_id: uuid.UUID | None,
        limit: int,
        offset: int,
    ) -> Page[RecommendationOut]:
        where = [Recommendation.company_id == access.company_id]
        if status is not None:
            where.append(Recommendation.status == status)
        if gap_analysis_id is not None:
            where.append(Recommendation.gap_analysis_id == gap_analysis_id)
        total = await self._s.scalar(select(func.count()).select_from(Recommendation).where(*where))
        rows = (
            await self._s.scalars(
                select(Recommendation)
                .where(*where)
                .order_by(
                    Recommendation.priority_score.desc().nulls_last(),
                    Recommendation.created_at.desc(),
                    Recommendation.id,
                )
                .limit(limit)
                .offset(offset)
            )
        ).all()
        return Page(
            items=[RecommendationOut.model_validate(r) for r in rows],
            total=total or 0,
            limit=limit,
            offset=offset,
        )

    async def company_of_recommendation(self, rec_id: uuid.UUID) -> uuid.UUID | None:
        return await self._s.scalar(
            select(Recommendation.company_id).where(Recommendation.id == rec_id)
        )

    async def get_recommendation(
        self, access: CompanyAccess, rec_id: uuid.UUID
    ) -> RecommendationOut:
        row = await self._s.scalar(
            select(Recommendation).where(
                Recommendation.id == rec_id, Recommendation.company_id == access.company_id
            )
        )
        if row is None:
            raise NotFoundError("Recommendation not found.")
        return RecommendationOut.model_validate(row)

    # --- Benchmarks ---------------------------------------------------------------------

    async def benchmarks(
        self, access: CompanyAccess, research_run_id: uuid.UUID | None
    ) -> BenchmarksOut:
        """Latest snapshot per competitor × dimension × metric (or those of one run)."""
        where = [CompetitorSnapshot.company_id == access.company_id]
        if research_run_id is not None:
            where.append(CompetitorSnapshot.research_run_id == research_run_id)
        latest = (
            select(CompetitorSnapshot)
            .where(*where)
            .ext(
                distinct_on(
                    CompetitorSnapshot.competitor_id,
                    CompetitorSnapshot.dimension,
                    CompetitorSnapshot.metric_key,
                )
            )
            .order_by(
                CompetitorSnapshot.competitor_id,
                CompetitorSnapshot.dimension,
                CompetitorSnapshot.metric_key,
                CompetitorSnapshot.observed_at.desc(),
                CompetitorSnapshot.id,
            )
        )
        snaps = (await self._s.scalars(latest)).all()
        names = dict(
            (
                await self._s.execute(
                    select(Competitor.id, Competitor.name).where(
                        Competitor.company_id == access.company_id
                    )
                )
            ).all()
        )
        rows: dict[uuid.UUID, BenchmarkRow] = {}
        for snap in snaps:
            row = rows.setdefault(
                snap.competitor_id,
                BenchmarkRow(
                    competitor_id=snap.competitor_id,
                    competitor_name=names.get(snap.competitor_id, ""),
                    dimensions={},
                ),
            )
            row.dimensions.setdefault(snap.dimension, []).append(
                BenchmarkCell(
                    metric_key=snap.metric_key,
                    available=snap.is_available,
                    value=snap.value,
                    normalized_score=snap.normalized_score,
                    evidence_ids=snap.evidence_ids,
                    observed_at=snap.observed_at,
                    research_run_id=snap.research_run_id,
                )
            )
        # A dimension marked unavailable earlier but measured later shows only the data.
        for row in rows.values():
            for dim, cells in row.dimensions.items():
                if any(c.available for c in cells):
                    row.dimensions[dim] = [c for c in cells if c.available]
        return BenchmarksOut(
            dimensions=DIMENSIONS,
            competitors=sorted(rows.values(), key=lambda r: r.competitor_name.lower()),
        )
