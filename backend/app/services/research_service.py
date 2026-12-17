"""API-facing research operations: validate, queue, read back."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import func, insert, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.research_agent import ResearchProviders
from app.api.deps import CompanyAccess, authorize_company
from app.core.config import Settings
from app.core.exceptions import (
    ConfigurationError,
    ConflictError,
    NotFoundError,
    RateLimitedError,
    UnprocessableError,
    db_error_sqlstate,
)
from app.core.security import CurrentUser
from app.db.database import Database
from app.db.models import Competitor, Evidence, MemberRole, ResearchRun, RunStatus
from app.schemas.common import Page
from app.schemas.research import EvidenceOut, ResearchRequest, ResearchRunOut

logger = structlog.get_logger(__name__)


class ResearchService:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def create_run(
        self,
        access: CompanyAccess,
        req: ResearchRequest,
        providers: ResearchProviders,
        settings: Settings,
        db: Database,
    ) -> ResearchRunOut:
        # Fail fast, with a clear reason, if research can't actually run.
        if providers.search is None:
            raise ConfigurationError(
                "Web search is not configured (set TAVILY_API_KEY).",
                details={"integration": "tavily"},
            )
        if req.include_website_extraction and providers.extraction is None:
            raise ConfigurationError(
                "Website extraction is not configured (set FIRECRAWL_API_KEY), "
                "or send include_website_extraction=false.",
                details={"integration": "firecrawl"},
            )

        competitor_ids = await self._resolve_competitors(access.company_id, req, settings)
        if not competitor_ids and not req.include_own_company:
            raise UnprocessableError("Nothing to research: add competitors or include the company.")

        since = datetime.now(UTC) - timedelta(days=1)
        recent = await self._s.scalar(
            select(func.count())
            .select_from(ResearchRun)
            .where(ResearchRun.company_id == access.company_id, ResearchRun.created_at >= since)
        )
        if (recent or 0) >= settings.research_max_runs_per_day:
            raise RateLimitedError(
                f"Research is limited to {settings.research_max_runs_per_day} runs per company "
                "per day.",
                details={"limit": settings.research_max_runs_per_day, "window": "24h"},
            )

        scope = {
            "competitor_ids": [str(c) for c in competitor_ids],
            "categories": [c.value for c in req.categories] if req.categories else None,
            "include_own_company": req.include_own_company,
            "include_website_extraction": req.include_website_extraction,
            "max_results_per_query": req.max_results_per_query,
            "provider_mode": "mock" if providers.mock else "live",
        }
        # Research runs are backend records (users cannot write them through the Data API),
        # so the row is created with the service role, after the checks above.
        try:
            async with db.service_session() as svc:
                run = (
                    await svc.scalars(
                        insert(ResearchRun)
                        .values(
                            company_id=access.company_id,
                            status=RunStatus.QUEUED,
                            research_scope=scope,
                            requested_by=access.user.id,
                        )
                        .returning(ResearchRun)
                    )
                ).one()
                out = ResearchRunOut.model_validate(run)
        except DBAPIError as exc:
            if db_error_sqlstate(exc) == "23505":  # research_runs_one_active_per_company
                raise ConflictError(
                    "A research run is already in progress for this company."
                ) from None
            raise
        logger.info(
            "research_run_queued", research_run_id=str(out.id), competitors=len(competitor_ids)
        )
        return out

    async def _resolve_competitors(
        self, company_id: uuid.UUID, req: ResearchRequest, settings: Settings
    ) -> list[uuid.UUID]:
        stmt = select(Competitor.id).where(Competitor.company_id == company_id)
        if req.competitor_ids is not None:
            wanted = list(dict.fromkeys(req.competitor_ids))
            found = set((await self._s.scalars(stmt.where(Competitor.id.in_(wanted)))).all())
            missing = [str(c) for c in wanted if c not in found]
            if missing:
                raise UnprocessableError(
                    "Some competitors do not belong to this company.",
                    details={"competitor_ids": missing},
                )
            ids = wanted
        else:
            ids = list((await self._s.scalars(stmt.order_by(Competitor.created_at))).all())
        if len(ids) > settings.research_max_competitors_per_run:
            raise UnprocessableError(
                f"At most {settings.research_max_competitors_per_run} competitors per run; "
                "pass competitor_ids to choose.",
                details={"limit": settings.research_max_competitors_per_run},
            )
        return ids

    async def list_runs(
        self, access: CompanyAccess, *, limit: int, offset: int
    ) -> Page[ResearchRunOut]:
        cond = ResearchRun.company_id == access.company_id
        total = await self._s.scalar(select(func.count()).select_from(ResearchRun).where(cond))
        rows = (
            await self._s.scalars(
                select(ResearchRun)
                .where(cond)
                .order_by(ResearchRun.created_at.desc(), ResearchRun.id)
                .limit(limit)
                .offset(offset)
            )
        ).all()
        return Page(
            items=[ResearchRunOut.model_validate(r) for r in rows],
            total=int(total or 0),
            limit=limit,
            offset=offset,
        )

    async def get_run(self, user: CurrentUser, run_id: uuid.UUID) -> ResearchRunOut:
        run = await self._s.get(ResearchRun, run_id)
        if run is None:
            raise NotFoundError("Research run not found.")
        try:
            await authorize_company(self._s, user, run.company_id, MemberRole.VIEWER)
        except NotFoundError:
            raise NotFoundError("Research run not found.") from None
        return ResearchRunOut.model_validate(run)

    async def list_evidence(
        self,
        access: CompanyAccess,
        *,
        competitor_id: uuid.UUID | None,
        own_company: bool,
        category: str | None,
        research_run_id: uuid.UUID | None,
        min_confidence: float | None,
        limit: int,
        offset: int,
    ) -> Page[EvidenceOut]:
        cond = [Evidence.company_id == access.company_id]
        if competitor_id is not None:
            cond.append(Evidence.competitor_id == competitor_id)
        if own_company:
            cond.append(Evidence.competitor_id.is_(None))
        if category:
            cond.append(Evidence.category == category)
        if research_run_id is not None:
            cond.append(Evidence.research_run_id == research_run_id)
        if min_confidence is not None:
            cond.append(Evidence.confidence >= min_confidence)
        total = await self._s.scalar(select(func.count()).select_from(Evidence).where(*cond))
        rows = (
            await self._s.scalars(
                select(Evidence)
                .where(*cond)
                .order_by(Evidence.collected_at.desc(), Evidence.confidence.desc(), Evidence.id)
                .limit(limit)
                .offset(offset)
            )
        ).all()
        return Page(
            items=[EvidenceOut.model_validate(e) for e in rows],
            total=int(total or 0),
            limit=limit,
            offset=offset,
        )
