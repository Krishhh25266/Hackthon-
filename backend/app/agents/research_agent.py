"""Executes a research run: plan → search / extract (concurrently) → persist.

Runs in the background, outside the user's request, so it uses a service
session (``service_role``) and scopes every query by ``company_id`` itself.

Reliability rules:
  * each provider call is isolated: one failure never sinks the run; it is
    counted and the run ends ``partially_completed``
  * results are saved as they arrive, in short transactions, so finished work
    survives a later crash
  * nothing is invented: an empty or failed search stores nothing, and the
    run's stats say so
  * any unexpected error marks the run ``failed`` with a safe message
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
from sqlalchemy import select, update

from app.core.config import Integration, Settings
from app.db.database import Database
from app.db.models import (
    ClaimType,
    Company,
    Competitor,
    Evidence,
    MemoryOperation,
    ResearchRun,
    RunStatus,
    SourceDocument,
    VerificationStatus,
)
from app.integrations.memory.types import MemoryProvider, MemoryProviderError
from app.integrations.mock_research import MockExtractionProvider, MockSearchProvider
from app.integrations.research.types import (
    ExtractedPage,
    ExtractionProvider,
    ResearchProviderError,
    SearchHit,
    SearchProvider,
)
from app.memory.banks import kind_of
from app.memory.gateway import CompanyMemory, record_event
from app.memory.records import (
    KIND_COMPANY_PROFILE,
    KIND_RESEARCH_EVIDENCE,
    KIND_RESEARCH_RUN,
    KIND_USER_NOTE,
    EvidenceRecord,
    company_profile_items,
    provenance_for,
    research_items,
)
from app.research.plan import ResearchCategory, ResearchSubject, SearchTask, plan_search_tasks
from app.research.scoring import classify_source, confidence
from app.research.url_safety import hostname, is_public_http_url

logger = structlog.get_logger(__name__)

WEBSITE_CATEGORY = "website"
MAX_CONTENT_CHARS = 200_000
MAX_CLAIM_CHARS = 2_000
MAX_RECORDED_ERRORS = 50
PRIOR_MAX_ITEMS = 15
PRIOR_OUTDATED_AFTER_DAYS = 90


# --- Providers ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ResearchProviders:
    search: SearchProvider | None
    extraction: ExtractionProvider | None
    mock: bool = False


def build_providers(settings: Settings) -> ResearchProviders:
    if settings.research_provider_mode == "mock":
        logger.warning("research_mock_mode", note="results are labelled mock data")
        return ResearchProviders(MockSearchProvider(), MockExtractionProvider(), mock=True)
    status = settings.integration_status()
    search = extraction = None
    if status[Integration.TAVILY]:
        from app.integrations.tavily_client import TavilySearchProvider

        assert settings.tavily_api_key is not None  # noqa: S101
        search = TavilySearchProvider(
            settings.tavily_api_key.get_secret_value(),
            timeout_seconds=settings.research_timeout_seconds,
        )
    if status[Integration.FIRECRAWL]:
        from app.integrations.firecrawl_client import FirecrawlExtractionProvider

        assert settings.firecrawl_api_key is not None  # noqa: S101
        extraction = FirecrawlExtractionProvider(
            settings.firecrawl_api_key.get_secret_value(),
            timeout_seconds=settings.research_timeout_seconds,
        )
    return ResearchProviders(search, extraction)


# --- Run bookkeeping ---------------------------------------------------------------------


@dataclass
class RunStats:
    searches_attempted: int = 0
    searches_succeeded: int = 0
    searches_failed: int = 0
    searches_empty: int = 0
    extractions_attempted: int = 0
    extractions_succeeded: int = 0
    extractions_failed: int = 0
    documents_saved: int = 0
    evidence_saved: int = 0
    duplicates_skipped: int = 0
    unsafe_urls_skipped: int = 0
    evidence_by_category: dict[str, int] = field(default_factory=dict)
    errors: list[dict[str, Any]] = field(default_factory=list)
    mock_data: bool = False
    # Outcome of saving this run to the company's memory (Phase 5).
    memory: dict[str, Any] | None = None
    # What the company's memory already held when the run started (earlier research,
    # team notes): context, labelled with provenance; never stored as new evidence.
    memory_prior: dict[str, Any] | None = None

    def record_error(self, kind: str, subject: str, detail: str, provider: str | None) -> None:
        if len(self.errors) < MAX_RECORDED_ERRORS:
            self.errors.append(
                {"task": kind, "subject": subject, "provider": provider, "message": detail}
            )

    def as_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items()}

    @property
    def attempted(self) -> int:
        return self.searches_attempted + self.extractions_attempted

    @property
    def failed(self) -> int:
        return self.searches_failed + self.extractions_failed

    def final_status(self) -> RunStatus:
        if self.attempted and self.failed == self.attempted:
            return RunStatus.FAILED
        if self.failed:
            return RunStatus.PARTIALLY_COMPLETED
        return RunStatus.COMPLETED


async def fail_stale_runs(
    db: Database, *, older_than_minutes: int, company_id: uuid.UUID | None = None
) -> int:
    """Mark queued/running runs that can no longer be progressing as failed
    (e.g. the server restarted mid-run), so they don't block new runs."""
    cutoff = datetime.now(UTC) - timedelta(minutes=older_than_minutes)
    async with db.service_session() as s:
        stmt = (
            update(ResearchRun)
            .where(
                ResearchRun.status.in_([RunStatus.QUEUED, RunStatus.RUNNING]),
                ResearchRun.created_at < cutoff,
            )
            .values(
                status=RunStatus.FAILED,
                error_message="Interrupted before completion (timed out or server restarted).",
                completed_at=datetime.now(UTC),
            )
        )
        if company_id is not None:
            stmt = stmt.where(ResearchRun.company_id == company_id)
        result = await s.execute(stmt)
        return int(result.rowcount or 0)  # type: ignore[attr-defined]


# --- Agent ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Outcome:
    kind: str  # "search" | "extraction"
    subject: ResearchSubject
    task: SearchTask | None
    hits: list[SearchHit] = field(default_factory=list)
    page: ExtractedPage | None = None
    error: ResearchProviderError | None = None


class ResearchAgent:
    def __init__(
        self,
        db: Database,
        providers: ResearchProviders,
        settings: Settings,
        memory: MemoryProvider | None = None,
    ) -> None:
        self._db = db
        self._providers = providers
        self._settings = settings
        self._memory = memory

    async def run(self, run_id: uuid.UUID, company_id: uuid.UUID) -> None:
        log = logger.bind(research_run_id=str(run_id), company_id=str(company_id))
        try:
            await self._run(run_id, company_id, log)
        except Exception:
            log.exception("research_run_crashed")
            await self._finish(
                run_id,
                company_id,
                RunStatus.FAILED,
                None,
                "Research failed due to an internal error.",
            )

    async def _run(self, run_id: uuid.UUID, company_id: uuid.UUID, log: Any) -> None:
        async with self._db.service_session() as s:
            run = (
                await s.execute(
                    select(ResearchRun)
                    .where(ResearchRun.id == run_id, ResearchRun.company_id == company_id)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if run is None or run.status != RunStatus.QUEUED:
                log.warning("research_run_not_queued")
                return
            run.status = RunStatus.RUNNING
            run.started_at = datetime.now(UTC)
            scope = dict(run.research_scope)
            requested_by = run.requested_by
            company = await s.get(Company, company_id)
            competitor_ids = [uuid.UUID(c) for c in scope.get("competitor_ids", [])]
            competitors = (
                (
                    await s.scalars(
                        select(Competitor).where(
                            Competitor.company_id == company_id, Competitor.id.in_(competitor_ids)
                        )
                    )
                ).all()
                if competitor_ids
                else []
            )
        if company is None:  # deleted meanwhile; cascade removed the run too
            return

        subjects = self._subjects(company, competitors, scope)
        override = [ResearchCategory(c) for c in scope.get("categories") or []] or None
        tasks = plan_search_tasks(subjects, company.industry, override)
        targets = (
            [s for s in subjects if s.website] if scope.get("include_website_extraction") else []
        )
        stats = RunStats(mock_data=self._providers.mock)
        stats.memory_prior = await self._recall_prior(company, competitors, log)
        log.info("research_run_started", searches=len(tasks), extractions=len(targets))

        seen: set[tuple[uuid.UUID | None, str]] = set()
        sem = asyncio.Semaphore(self._settings.research_max_concurrency)
        max_results = int(scope.get("max_results_per_query", 5))

        coros = [self._search(sem, t, max_results) for t in tasks]
        coros += [self._extract(sem, subj, stats) for subj in targets]
        for next_done in asyncio.as_completed(coros):
            outcome = await next_done
            if outcome is None:
                continue
            await self._persist(run_id, company_id, outcome, stats, seen)

        status = stats.final_status()
        message = None
        if status is RunStatus.FAILED:
            message = "All research requests failed. See stats.errors for details."
        stats.memory = await self._remember(
            run_id, company, competitors, stats, log, requested_by=requested_by
        )
        await self._finish(run_id, company_id, status, stats, message)
        log.info(
            "research_run_finished",
            status=status.value,
            evidence=stats.evidence_saved,
            failed=stats.failed,
        )

    def _subjects(
        self, company: Company, competitors: Any, scope: dict[str, Any]
    ) -> list[ResearchSubject]:
        subjects: list[ResearchSubject] = []
        if scope.get("include_own_company", True):
            subjects.append(
                ResearchSubject(
                    competitor_id=None,
                    name=company.name,
                    website=company.website,
                    relationship=None,
                    market=company.country,
                )
            )
        for c in competitors:
            subjects.append(
                ResearchSubject(
                    competitor_id=c.id,
                    name=c.name,
                    website=c.website,
                    relationship=c.relationship_type,
                    market=c.geographic_market or company.country,
                )
            )
        return subjects

    # --- Memory ---------------------------------------------------------------------------

    async def _remember(
        self,
        run_id: uuid.UUID,
        company: Company,
        competitors: Any,
        stats: RunStats,
        log: Any,
        *,
        requested_by: uuid.UUID | None = None,
    ) -> dict[str, Any]:
        """Save the run's best evidence to the company's memory, then wait (up to
        MEMORY_CONFIRM_SECONDS) for the memory service to finish storing it. Memory
        problems are reported in the run's stats; they never change the research outcome."""
        if self._memory is None:
            return {"status": "skipped", "reason": "memory_not_configured"}
        reason = None
        if stats.mock_data:
            reason = "mock_data"  # mock output must never enter a company's memory
        elif stats.evidence_saved == 0 or self._settings.memory_research_max_items == 0:
            reason = "no_evidence"
        if reason:
            await record_event(
                self._db,
                company.id,
                MemoryOperation.RETAIN,
                "skipped",
                category=KIND_RESEARCH_EVIDENCE,
                entity_type="research_run",
                entity_id=run_id,
                metadata={"reason": reason},
            )
            return {"status": "skipped", "reason": reason}
        try:
            async with asyncio.timeout(self._settings.hindsight_timeout_seconds * 3):
                memory = await CompanyMemory.open(
                    self._db, self._memory, self._settings, company.id
                )
                await memory.retain(
                    company_profile_items(company, competitors), category=KIND_COMPANY_PROFILE
                )
                evidence = await self._top_evidence(run_id, company, competitors)
                receipt = await memory.retain(
                    research_items(
                        company.id, run_id, evidence, stats.as_dict(), requested_by=requested_by
                    ),
                    category=KIND_RESEARCH_EVIDENCE,
                    entity_type="research_run",
                    entity_id=run_id,
                    document_id=f"research-run-{run_id}",
                )
        except MemoryProviderError as exc:
            return {"status": "failed", "message": exc.message}
        except TimeoutError:
            log.warning("research_memory_timeout")
            return {"status": "failed", "message": "Saving to memory timed out."}
        except Exception:
            log.exception("research_memory_failed")
            return {"status": "failed", "message": "Saving to memory failed (internal error)."}
        # "stored": the memory service finished; "pending": still processing at the
        # deadline (it normally completes shortly after); "failed" / "unknown" otherwise.
        try:
            stored = await memory.confirm(
                receipt, timeout_seconds=self._settings.memory_confirm_seconds
            )
        except Exception:
            log.exception("research_memory_confirm_failed")
            stored = "unknown"
        return {
            "status": "retained",
            "storage": stored,
            "evidence_items": len(evidence),
            "items": receipt.items,
            "processed_async": receipt.processed_async,
        }

    async def _recall_prior(self, company: Company, competitors: Any, log: Any) -> dict[str, Any]:
        """Read what earlier research and the team recorded about these subjects. It is
        reported with the run as context, labelled with provenance and age; it is never
        copied into this run's evidence (only fresh sources become evidence)."""
        if self._memory is None:
            return {"status": "not_configured", "items": []}
        names = ", ".join([company.name, *(c.name for c in competitors)])
        query = f"Earlier research findings and team notes about {names}"
        try:
            async with asyncio.timeout(self._settings.hindsight_timeout_seconds):
                memory = await CompanyMemory.open(
                    self._db, self._memory, self._settings, company.id
                )
                hits = await memory.recall(
                    query,
                    kinds=[KIND_RESEARCH_EVIDENCE, KIND_RESEARCH_RUN, KIND_USER_NOTE],
                    budget="low",
                    max_tokens=2000,
                )
        except MemoryProviderError as exc:
            return {"status": "failed", "message": exc.message, "items": []}
        except Exception:
            log.exception("research_memory_recall_failed")
            return {"status": "failed", "message": "Reading memory failed.", "items": []}
        cutoff = datetime.now(UTC) - timedelta(days=PRIOR_OUTDATED_AFTER_DAYS)
        items = []
        for h in hits[:PRIOR_MAX_ITEMS]:
            kind = kind_of(h.tags) or h.metadata.get("kind")
            when = _parse_time(h.mentioned_at or h.occurred_start)
            items.append(
                {
                    "id": h.id,
                    "kind": kind,
                    "provenance": provenance_for(kind, h.type),
                    "excerpt": h.text[:300],
                    "mentioned_at": h.mentioned_at,
                    "may_be_outdated": when is not None and when < cutoff,
                }
            )
        return {"status": "used" if items else "empty", "items": items}

    async def _top_evidence(
        self, run_id: uuid.UUID, company: Company, competitors: Any
    ) -> list[EvidenceRecord]:
        names = {c.id: c.name for c in competitors}
        async with self._db.service_session() as s:
            rows = (
                await s.scalars(
                    select(Evidence)
                    .where(Evidence.company_id == company.id, Evidence.research_run_id == run_id)
                    .order_by(Evidence.confidence.desc(), Evidence.created_at)
                    .limit(self._settings.memory_research_max_items)
                )
            ).all()
        return [
            EvidenceRecord(
                id=e.id,
                claim=e.claim,
                category=e.category,
                source_url=e.source_url,
                source_title=e.source_title,
                source_type=e.source_type,
                confidence=float(e.confidence) if e.confidence is not None else None,
                publication_date=e.publication_date,
                collected_at=e.collected_at,
                competitor_id=e.competitor_id,
                subject_name=names.get(e.competitor_id, company.name)
                if e.competitor_id
                else company.name,
            )
            for e in rows
        ]

    async def _search(self, sem: asyncio.Semaphore, task: SearchTask, max_results: int) -> _Outcome:
        assert self._providers.search is not None  # noqa: S101
        async with sem:
            try:
                hits = await asyncio.wait_for(
                    self._providers.search.search(
                        task.query,
                        max_results=max_results,
                        news=task.news,
                        time_range=task.time_range,
                    ),
                    timeout=self._settings.research_timeout_seconds + 10,
                )
                return _Outcome("search", task.subject, task, hits=hits)
            except ResearchProviderError as exc:
                return _Outcome("search", task.subject, task, error=exc)
            except TimeoutError:
                return _Outcome(
                    "search",
                    task.subject,
                    task,
                    error=ResearchProviderError(
                        "Search timed out.", provider=self._providers.search.name, retryable=True
                    ),
                )

    async def _extract(
        self, sem: asyncio.Semaphore, subject: ResearchSubject, stats: RunStats
    ) -> _Outcome | None:
        assert self._providers.extraction is not None and subject.website  # noqa: S101
        if not is_public_http_url(subject.website):
            stats.unsafe_urls_skipped += 1
            return None
        async with sem:
            try:
                page = await asyncio.wait_for(
                    self._providers.extraction.extract(subject.website),
                    timeout=self._settings.research_timeout_seconds + 10,
                )
                return _Outcome("extraction", subject, None, page=page)
            except ResearchProviderError as exc:
                return _Outcome("extraction", subject, None, error=exc)
            except TimeoutError:
                return _Outcome(
                    "extraction",
                    subject,
                    None,
                    error=ResearchProviderError(
                        "Extraction timed out.",
                        provider=self._providers.extraction.name,
                        retryable=True,
                    ),
                )

    async def _persist(
        self,
        run_id: uuid.UUID,
        company_id: uuid.UUID,
        outcome: _Outcome,
        stats: RunStats,
        seen: set[tuple[uuid.UUID | None, str]],
    ) -> None:
        subject = outcome.subject
        official = hostname(subject.website) if subject.website else None
        if outcome.kind == "search":
            stats.searches_attempted += 1
        else:
            stats.extractions_attempted += 1
        if outcome.error is not None:
            if outcome.kind == "search":
                stats.searches_failed += 1
            else:
                stats.extractions_failed += 1
            stats.record_error(
                outcome.kind, subject.name, outcome.error.message, outcome.error.provider
            )
            return

        docs: list[tuple[SourceDocument, Evidence]] = []
        if outcome.kind == "search":
            assert outcome.task is not None  # noqa: S101
            stats.searches_succeeded += 1
            if not outcome.hits:
                stats.searches_empty += 1
            for hit in outcome.hits:
                pair = self._from_hit(run_id, company_id, outcome.task, hit, official, stats, seen)
                if pair:
                    docs.append(pair)
        else:
            stats.extractions_succeeded += 1
            assert outcome.page is not None  # noqa: S101
            pair = self._from_page(run_id, company_id, subject, outcome.page, official, stats, seen)
            if pair:
                docs.append(pair)

        if not docs:
            return
        async with self._db.service_session() as s:
            for doc, ev in docs:
                s.add(doc)
                await s.flush()
                ev.source_document_id = doc.id
                s.add(ev)
        stats.documents_saved += len(docs)
        stats.evidence_saved += len(docs)
        for _, ev in docs:
            stats.evidence_by_category[ev.category] = (
                stats.evidence_by_category.get(ev.category, 0) + 1
            )

    def _dedupe(
        self,
        competitor_id: uuid.UUID | None,
        url: str,
        stats: RunStats,
        seen: set[tuple[uuid.UUID | None, str]],
    ) -> bool:
        key = (competitor_id, url)
        if key in seen:
            stats.duplicates_skipped += 1
            return False
        seen.add(key)
        return True

    def _from_hit(
        self,
        run_id: uuid.UUID,
        company_id: uuid.UUID,
        task: SearchTask,
        hit: SearchHit,
        official: str | None,
        stats: RunStats,
        seen: set[tuple[uuid.UUID | None, str]],
    ) -> tuple[SourceDocument, Evidence] | None:
        if not self._providers.mock and not is_public_http_url(hit.url):
            stats.unsafe_urls_skipped += 1
            return None
        claim = (hit.excerpt or hit.title or "").strip()
        if not claim or not self._dedupe(task.subject.competitor_id, hit.url, stats, seen):
            return None
        source_type = classify_source(
            hit.url, official_domain=official, news=task.news, mock=self._providers.mock
        )
        doc = self._document(
            run_id,
            company_id,
            task.subject.competitor_id,
            hit.url,
            hit.title,
            source_type,
            hit.provider,
            "search",
            hit.excerpt,
            hit.publication_date,
            {"query": task.query, **hit.raw},
        )
        ev = Evidence(
            company_id=company_id,
            competitor_id=task.subject.competitor_id,
            research_run_id=run_id,
            category=task.category.value,
            claim=claim[:MAX_CLAIM_CHARS],
            # A source excerpt: what the source says, not yet checked by us.
            claim_type=ClaimType.FACT,
            verification_status=VerificationStatus.UNVERIFIED,
            source_url=hit.url,
            source_title=hit.title,
            source_type=source_type,
            publication_date=hit.publication_date,
            geographic_context=task.subject.market,
            confidence=confidence(source_type, hit.relevance),
            metadata_={
                "evidence_kind": "source_excerpt",
                "query": task.query,
                "provider": hit.provider,
                "relevance": hit.relevance,
                "mock": self._providers.mock,
            },
        )
        return doc, ev

    def _from_page(
        self,
        run_id: uuid.UUID,
        company_id: uuid.UUID,
        subject: ResearchSubject,
        page: ExtractedPage,
        official: str | None,
        stats: RunStats,
        seen: set[tuple[uuid.UUID | None, str]],
    ) -> tuple[SourceDocument, Evidence] | None:
        url = page.url if is_public_http_url(page.url) else subject.website or page.url
        summary = (page.description or (page.markdown or "")[:1000]).strip()
        if not summary or not self._dedupe(subject.competitor_id, url, stats, seen):
            return None
        source_type = classify_source(
            url, official_domain=official or hostname(url), news=False, mock=self._providers.mock
        )
        doc = self._document(
            run_id,
            company_id,
            subject.competitor_id,
            url,
            page.title,
            source_type,
            page.provider,
            "extraction",
            page.markdown,
            page.publication_date,
            page.metadata,
        )
        ev = Evidence(
            company_id=company_id,
            competitor_id=subject.competitor_id,
            research_run_id=run_id,
            category=WEBSITE_CATEGORY,
            claim=summary[:MAX_CLAIM_CHARS],
            # The company's own description of itself: self-reported positioning.
            claim_type=ClaimType.FACT,
            verification_status=VerificationStatus.UNVERIFIED,
            source_url=url,
            source_title=page.title,
            source_type=source_type,
            publication_date=page.publication_date,
            geographic_context=subject.market,
            confidence=confidence(source_type, 1.0),
            metadata_={
                "evidence_kind": "page_summary",
                "provider": page.provider,
                "self_reported": source_type == "official_website",
                "mock": self._providers.mock,
            },
        )
        return doc, ev

    @staticmethod
    def _document(
        run_id: uuid.UUID,
        company_id: uuid.UUID,
        competitor_id: uuid.UUID | None,
        url: str,
        title: str | None,
        source_type: str,
        provider: str,
        method: str,
        content: str | None,
        published: Any,
        metadata: dict[str, Any],
    ) -> SourceDocument:
        digest = hashlib.sha256(content.encode()).hexdigest() if content else None
        return SourceDocument(
            company_id=company_id,
            research_run_id=run_id,
            competitor_id=competitor_id,
            url=url[:4096],
            title=title[:1000] if title else None,
            source_type=source_type,
            provider=provider,
            retrieval_method=method,
            content=content[:MAX_CONTENT_CHARS] if content else None,
            content_sha256=digest,
            content_truncated=bool(content and len(content) > MAX_CONTENT_CHARS),
            publication_date=published,
            metadata_=metadata,
        )

    async def _finish(
        self,
        run_id: uuid.UUID,
        company_id: uuid.UUID,
        status: RunStatus,
        stats: RunStats | None,
        message: str | None,
    ) -> None:
        values: dict[str, Any] = {
            "status": status,
            "completed_at": datetime.now(UTC),
            "error_message": message,
        }
        if stats is not None:
            values["stats"] = stats.as_dict()
        try:
            async with self._db.service_session() as s:
                await s.execute(
                    update(ResearchRun)
                    .where(ResearchRun.id == run_id, ResearchRun.company_id == company_id)
                    .values(**values)
                )
        except Exception:
            logger.exception("research_run_finish_failed", research_run_id=str(run_id))


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
