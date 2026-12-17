"""Executes an analysis: benchmark extraction → gap analysis → strategy → priority.

Runs in the background with a service session, scoping every query by company_id.
Reliability and honesty rules:
  * the model only sees this company's data; every output is grounded (see
    app/intelligence/grounding.py) before it is stored
  * a failed extraction for one subject doesn't sink the run (partially_completed);
    a failed gap analysis does (failed); a failed strategy step keeps the gaps
    (partially_completed, no recommendations)
  * historical memory is context only, labelled, and never cited as evidence
  * the team's own record of earlier recommendations (status, decisions, actions,
    measured outcomes with their attribution) is given to the strategy step, so it
    builds on what was done instead of repeating rejected ideas
  * memory problems are reported in stats and never change the analysis outcome
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
from sqlalchemy import insert, select, update

from app.core.config import Settings
from app.db.database import Database
from app.db.models import (
    BusinessAction,
    BusinessMetric,
    Company,
    Competitor,
    CompetitorSnapshot,
    Evidence,
    GapAnalysis,
    Outcome,
    Recommendation,
    RecommendationEvent,
    RunStatus,
)
from app.integrations.llm.types import LLMError, LLMProvider, LLMResult, T
from app.integrations.memory.types import MemoryProvider, MemoryProviderError
from app.intelligence import llm_schemas as s
from app.intelligence import prompts
from app.intelligence.grounding import (
    SELF,
    EvidencePack,
    ExtractionResult,
    Subject,
    ValidGapAnalysis,
    build_pack,
    validate_extraction,
    validate_gap_analysis,
    validate_strategy,
)
from app.intelligence.scoring import PRIORITY_WEIGHTS, SINGLE_SOURCE_FACTOR
from app.memory.banks import kind_of
from app.memory.gateway import CompanyMemory
from app.memory.records import (
    KIND_ACTION,
    KIND_ANALYSIS_SUMMARY,
    KIND_COMPANY_PROFILE,
    KIND_DECISION,
    KIND_OUTCOME,
    KIND_RECOMMENDATION,
    KIND_RESEARCH_RUN,
    KIND_USER_NOTE,
    analysis_items,
    provenance_for,
)

logger = structlog.get_logger(__name__)

MEMORY_KINDS = [
    KIND_COMPANY_PROFILE,
    KIND_USER_NOTE,
    KIND_RESEARCH_RUN,
    KIND_ANALYSIS_SUMMARY,
    KIND_RECOMMENDATION,
    KIND_DECISION,
    KIND_ACTION,
    KIND_OUTCOME,
]
PREVIOUS_RECOMMENDATIONS = 30
OUTDATED_AFTER_DAYS = 90
EXTRACTION_CONCURRENCY = 3


async def fail_stale_analyses(
    db: Database, *, older_than_minutes: int, company_id: uuid.UUID | None = None
) -> int:
    cutoff = datetime.now(UTC) - timedelta(minutes=older_than_minutes)
    async with db.service_session() as sess:
        stmt = (
            update(GapAnalysis)
            .where(
                GapAnalysis.status.in_([RunStatus.QUEUED, RunStatus.RUNNING]),
                GapAnalysis.created_at < cutoff,
            )
            .values(
                status=RunStatus.FAILED,
                error_message="Interrupted before completion (timed out or server restarted).",
                completed_at=datetime.now(UTC),
            )
        )
        if company_id is not None:
            stmt = stmt.where(GapAnalysis.company_id == company_id)
        result = await sess.execute(stmt)
        return int(result.rowcount or 0)  # type: ignore[attr-defined]


def framework() -> dict[str, Any]:
    return {
        "dimensions": prompts.DIMENSIONS,
        "priority_formula": (
            "priority = 0.4*expected_impact + 0.3*feasibility + 0.2*evidence_confidence "
            "+ 0.1*strategic_fit"
        ),
        "weights": {k: float(v) for k, v in PRIORITY_WEIGHTS.items()},
        "evidence_confidence_rule": (
            "100 x mean confidence of the evidence a recommendation cites (including the "
            f"evidence of the gaps it addresses), x {SINGLE_SOURCE_FACTOR} when it all "
            "comes from one source; 0 without evidence"
        ),
        "factor_sources": {
            "expected_impact": "ai_estimate",
            "feasibility": "ai_estimate",
            "strategic_fit": "ai_estimate",
            "evidence_confidence": "computed",
        },
    }


class AnalysisAgent:
    def __init__(
        self,
        db: Database,
        llm: LLMProvider,
        settings: Settings,
        memory: MemoryProvider | None = None,
    ) -> None:
        self._db = db
        self._llm = llm
        self._settings = settings
        self._memory = memory
        self._usage = {"calls": 0, "input_tokens": 0, "output_tokens": 0}
        self._model: str | None = None

    async def run(self, analysis_id: uuid.UUID, company_id: uuid.UUID) -> None:
        log = logger.bind(gap_analysis_id=str(analysis_id), company_id=str(company_id))
        try:
            await self._run(analysis_id, company_id, log)
        except Exception:
            log.exception("analysis_crashed")
            await self._update(
                analysis_id,
                company_id,
                status=RunStatus.FAILED,
                error_message="Analysis failed due to an internal error.",
                completed_at=datetime.now(UTC),
            )

    # --- Orchestration ------------------------------------------------------------------

    async def _run(self, analysis_id: uuid.UUID, company_id: uuid.UUID, log: Any) -> None:
        async with self._db.service_session() as sess:
            analysis = (
                await sess.execute(
                    select(GapAnalysis)
                    .where(GapAnalysis.id == analysis_id, GapAnalysis.company_id == company_id)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if analysis is None or analysis.status != RunStatus.QUEUED:
                log.warning("analysis_not_queued")
                return
            analysis.status = RunStatus.RUNNING
            analysis.started_at = datetime.now(UTC)
            run_id = analysis.research_run_id
            max_recs = int(analysis.framework.get("max_recommendations", 5))
            company = await sess.get(Company, company_id)
            competitors = (
                await sess.scalars(
                    select(Competitor)
                    .where(Competitor.company_id == company_id)
                    .order_by(Competitor.created_at, Competitor.id)
                )
            ).all()
            metrics = (
                await sess.scalars(
                    select(BusinessMetric)
                    .where(BusinessMetric.company_id == company_id)
                    .order_by(BusinessMetric.created_at.desc())
                    .limit(50)
                )
            ).all()
            rows = (
                await sess.scalars(
                    select(Evidence).where(
                        Evidence.company_id == company_id, Evidence.research_run_id == run_id
                    )
                )
            ).all()
        if company is None:
            return

        subjects = [Subject(SELF, company.name, None, None)] + [
            Subject(f"C{i}", c.name, c.id, c.relationship_type.value)
            for i, c in enumerate(competitors, start=1)
        ]
        pack = build_pack(subjects, rows, max_items=self._settings.analysis_max_evidence_items)
        stats: dict[str, Any] = {
            "evidence_items": len(pack.evidence),
            "evidence_available": len(rows),
            "subjects": len(subjects),
            "errors": [],
        }
        if not pack.evidence:
            await self._finish_failed(analysis_id, company_id, stats, "No evidence to analyze.")
            return
        log.info("analysis_started", evidence=len(pack.evidence), subjects=len(subjects))

        memory_context, memory_items = await self._recall(company, log)

        # 1. Benchmark extraction, per subject with evidence.
        extraction = await self._extract_all(pack, stats)
        await self._save_snapshots(company_id, run_id, pack, extraction)

        # 2. Gap analysis.
        try:
            gap_out = await self._generate(
                s.GapAnalysisOutput,
                prompts.gap_instructions(company.name),
                self._analysis_doc(company, metrics, pack, extraction, memory_items),
            )
        except LLMError as exc:
            stats["errors"].append({"stage": "gap_analysis", "message": exc.message})
            await self._finish_failed(
                analysis_id,
                company_id,
                stats,
                f"Gap analysis failed: {exc.message}",
                memory_context=memory_context,
            )
            return
        gaps = validate_gap_analysis(gap_out.parsed, pack)
        stats.update(gaps=len(gaps.gaps), opportunities=len(gaps.opportunities))
        await self._update(
            analysis_id,
            company_id,
            summary=gaps.summary,
            comparisons=gaps.comparisons,
            gaps=gaps.gaps,
            opportunities=gaps.opportunities,
            evidence_ids=list(gaps.evidence),
            memory_context=memory_context,
            framework={
                **framework(),
                "max_recommendations": max_recs,
                "subjects": [
                    {
                        "alias": sub.alias,
                        "name": sub.name,
                        "competitor_id": str(sub.competitor_id) if sub.competitor_id else None,
                    }
                    for sub in subjects
                ],
                "unavailable_data": gaps.unavailable_data,
            },
        )

        # 3. Strategy + priority.
        recommendations: list[dict[str, Any]] = []
        strategy_error = None
        previous = await self._previous_recommendations(company_id, analysis_id)
        stats["previous_recommendations"] = len(previous)
        if gaps.gaps or gaps.opportunities:
            try:
                strat = await self._generate(
                    s.StrategyOutput,
                    prompts.strategy_instructions(company.name, max_recs),
                    self._strategy_doc(company, metrics, pack, gaps, memory_items, previous),
                )
                drafts = validate_strategy(strat.parsed, pack, gaps, limit=max_recs)
                recommendations = await self._save_recommendations(company_id, analysis_id, drafts)
            except LLMError as exc:
                strategy_error = exc.message
                stats["errors"].append({"stage": "strategy", "message": exc.message})
        stats["recommendations"] = len(recommendations)

        stats["memory"] = await self._remember(company_id, analysis_id, gaps, recommendations, log)
        stats["llm"] = dict(self._usage)
        partial = bool(stats["extraction"]["failed"]) or strategy_error is not None
        await self._update(
            analysis_id,
            company_id,
            status=RunStatus.PARTIALLY_COMPLETED if partial else RunStatus.COMPLETED,
            error_message=f"Strategy step failed: {strategy_error}" if strategy_error else None,
            stats=stats,
            model=self._model,
            completed_at=datetime.now(UTC),
        )
        log.info("analysis_finished", recommendations=len(recommendations), partial=partial)

    # --- LLM ------------------------------------------------------------------------------

    async def _generate(self, schema: type[T], instructions: str, doc: str) -> LLMResult[T]:
        self._usage["calls"] += 1
        try:
            async with asyncio.timeout(self._settings.analysis_llm_timeout_seconds):
                result = await self._llm.generate(
                    schema,
                    instructions=instructions,
                    input=doc,
                    max_output_tokens=self._settings.analysis_max_output_tokens,
                )
        except TimeoutError:
            raise LLMError("The AI provider took too long to respond.", retryable=True) from None
        self._model = result.model
        self._usage["input_tokens"] += result.input_tokens or 0
        self._usage["output_tokens"] += result.output_tokens or 0
        return result

    async def _extract_all(
        self, pack: EvidencePack, stats: dict[str, Any]
    ) -> dict[str, ExtractionResult]:
        sem = asyncio.Semaphore(EXTRACTION_CONCURRENCY)
        targets = [a for a in pack.subjects if pack.for_subject(a)]
        failures: list[dict[str, str]] = []

        async def one(alias: str) -> tuple[str, ExtractionResult | None]:
            sub = pack.subjects[alias]
            evidence = [
                {
                    "id": e.alias,
                    "category": e.category,
                    "source_type": e.source_type,
                    "published": e.publication_date,
                    "text": e.excerpt,
                }
                for e in pack.for_subject(alias)
            ]
            async with sem:
                try:
                    res = await self._generate(
                        s.Extraction,
                        prompts.extraction_instructions(),
                        prompts.extraction_input(
                            {"alias": alias, "name": sub.name, "relationship": sub.relationship},
                            evidence,
                        ),
                    )
                except LLMError as exc:
                    failures.append(
                        {"stage": "extraction", "subject": sub.name, "message": exc.message}
                    )
                    return alias, None
            return alias, validate_extraction(res.parsed, alias, pack)

        results = dict(r for r in await asyncio.gather(*(one(a) for a in targets)) if r[1])
        stats["errors"].extend(failures)
        stats["extraction"] = {
            "subjects": len(targets),
            "failed": len(failures),
            "subjects_without_evidence": [
                pack.subjects[a].name for a in pack.subjects if a not in targets
            ],
            "observations_accepted": sum(len(r.accepted) for r in results.values()),
            "observations_rejected": sum(len(r.rejected) for r in results.values()),
            "rejections": [rej for r in results.values() for rej in r.rejected][:30],
            "unavailable": [
                {"subject": pack.subjects[a].name, "dimension": d, "reason": reason}
                for a, r in results.items()
                for d, reason in r.unavailable.items()
            ][:100],
        }
        return results

    # --- Inputs -------------------------------------------------------------------------

    @staticmethod
    def _company_doc(company: Company, metrics: Any) -> dict[str, Any]:
        profile = {
            "name": company.name,
            "industry": company.industry,
            "country": company.country,
            "operating_regions": company.operating_regions,
            "description": company.description,
            "business_model": company.business_model,
            "value_proposition": company.value_proposition,
            "target_customers": company.target_customers,
            "products_services": company.products_services,
            "strategic_goals": company.strategic_goals,
        }
        return {
            "company": {k: v for k, v in profile.items() if v not in (None, [], "")},
            "business_metrics": [
                {
                    "metric": m.metric_name,
                    "value": float(m.metric_value),
                    "unit": m.unit,
                    "period_start": m.period_start,
                    "period_end": m.period_end,
                }
                for m in metrics
            ],
        }

    @staticmethod
    def _observations(pack: EvidencePack, extraction: dict[str, ExtractionResult]) -> dict:
        obs, missing = [], []
        for alias, res in extraction.items():
            for o in res.accepted:
                obs.append(
                    {
                        "subject": alias,
                        "dimension": o.dimension,
                        "metric": o.metric_key,
                        "value": o.value_text,
                        "number": o.value_number,
                        "unit": o.unit,
                        "claim_type": o.claim_type,
                        "evidence_ids": [e.alias for e in o.evidence],
                    }
                )
            missing += [
                {"subject": alias, "dimension": d, "reason": r} for d, r in res.unavailable.items()
            ]
        return {"observations": obs, "unavailable": missing}

    @staticmethod
    def _evidence_doc(pack: EvidencePack) -> list[dict[str, Any]]:
        return [
            {
                "id": e.alias,
                "subject": e.subject,
                "category": e.category,
                "source_type": e.source_type,
                "published": e.publication_date,
                "text": e.excerpt,
            }
            for e in pack.evidence.values()
        ]

    def _analysis_doc(self, company, metrics, pack, extraction, memory_items) -> str:  # noqa: ANN001
        return prompts.analysis_input(
            **self._company_doc(company, metrics),
            competitors=[
                {"id": a, "name": sub.name, "relationship": sub.relationship}
                for a, sub in pack.subjects.items()
                if a != SELF
            ],
            **self._observations(pack, extraction),
            evidence=self._evidence_doc(pack),
            historical_memory=memory_items,
        )

    def _strategy_doc(
        self, company, metrics, pack, gaps: ValidGapAnalysis, memory_items, previous
    ) -> str:  # noqa: ANN001, E501
        alias = {e.id: e.alias for e in pack.evidence.values()}

        def aliases(ids: list[str]) -> list[str]:
            return [alias[uuid.UUID(i)] for i in ids if uuid.UUID(i) in alias]

        cmap = {str(sub.competitor_id): a for a, sub in pack.subjects.items() if sub.competitor_id}
        return prompts.analysis_input(
            **self._company_doc(company, metrics),
            gaps=[
                {
                    **g,
                    "evidence_ids": aliases(g["evidence_ids"]),
                    "competitor_ids": [cmap[c] for c in g["competitor_ids"] if c in cmap],
                }
                for g in gaps.gaps
            ],
            opportunities=[
                {**o, "evidence_ids": aliases(o["evidence_ids"])} for o in gaps.opportunities
            ],
            analysis_summary=gaps.summary,
            previous_recommendations=previous,
            evidence=self._evidence_doc(pack),
            historical_memory=memory_items,
        )

    async def _previous_recommendations(
        self, company_id: uuid.UUID, analysis_id: uuid.UUID
    ) -> list[dict[str, Any]]:
        """The team's record of earlier recommendations: what was decided (with the
        latest note), what was done and what was measured. From the database, so it is
        exact and available even without memory."""
        async with self._db.service_session() as sess:
            recs = (
                await sess.scalars(
                    select(Recommendation)
                    .where(
                        Recommendation.company_id == company_id,
                        Recommendation.gap_analysis_id.is_distinct_from(analysis_id),
                    )
                    .order_by(Recommendation.updated_at.desc(), Recommendation.id)
                    .limit(PREVIOUS_RECOMMENDATIONS)
                )
            ).all()
            ids = [r.id for r in recs]
            if not ids:
                return []
            events = (
                await sess.scalars(
                    select(RecommendationEvent)
                    .where(
                        RecommendationEvent.company_id == company_id,
                        RecommendationEvent.recommendation_id.in_(ids),
                        RecommendationEvent.actor_kind == "user",
                    )
                    .order_by(RecommendationEvent.created_at)
                )
            ).all()
            actions = (
                await sess.scalars(
                    select(BusinessAction).where(
                        BusinessAction.company_id == company_id,
                        BusinessAction.recommendation_id.in_(ids),
                    )
                )
            ).all()
            outcomes = (
                await sess.scalars(
                    select(Outcome)
                    .where(Outcome.company_id == company_id, Outcome.recommendation_id.in_(ids))
                    .order_by(Outcome.period_end.desc())
                )
            ).all()
        last_note = {e.recommendation_id: e.note for e in events if e.note}
        doc = []
        for r in recs:
            acts = [a for a in actions if a.recommendation_id == r.id]
            outs = [o for o in outcomes if o.recommendation_id == r.id][:5]
            doc.append(
                {
                    "title": r.title,
                    "status": r.status.value,
                    "source": r.source,
                    "decision_note": last_note.get(r.id),
                    "actions": [
                        {
                            "title": a.title,
                            "status": a.status.value,
                            "reported_outcome": a.actual_outcome,
                        }
                        for a in acts[:10]
                    ],
                    "measured_outcomes": [
                        {
                            "metric": o.metric_name,
                            "unit": o.unit,
                            "baseline": None
                            if o.baseline_value is None
                            else float(o.baseline_value),
                            "observed": float(o.observed_value),
                            "period": f"{o.period_start}..{o.period_end}",
                            "attribution": o.attribution.value,
                            "source": o.source,
                        }
                        for o in outs
                    ],
                }
            )
        return doc

    # --- Memory -------------------------------------------------------------------------

    async def _recall(self, company: Company, log: Any) -> tuple[dict[str, Any], list[dict]]:
        if self._memory is None:
            return {"status": "not_configured", "items": []}, []
        query = (
            f"Competitive position, strengths, gaps, strategy, earlier recommendations and "
            f"their outcomes for {company.name}"
        )
        try:
            memory = await CompanyMemory.open(self._db, self._memory, self._settings, company.id)
            hits = await memory.recall(query, kinds=MEMORY_KINDS, budget="mid", max_tokens=3000)
        except MemoryProviderError as exc:
            return {"status": "failed", "message": exc.message, "items": []}, []
        except Exception:
            log.exception("analysis_memory_recall_failed")
            return {"status": "failed", "message": "Memory recall failed.", "items": []}, []
        cutoff = datetime.now(UTC) - timedelta(days=OUTDATED_AFTER_DAYS)
        items, for_model = [], []
        for h in hits[:25]:
            kind = kind_of(h.tags) or h.metadata.get("kind")
            when = _parse_time(h.mentioned_at or h.occurred_start)
            outdated = when is not None and when < cutoff
            entry = {
                "id": h.id,
                "kind": kind,
                "provenance": provenance_for(kind, h.type),
                "mentioned_at": h.mentioned_at,
                "may_be_outdated": outdated,
            }
            items.append({**entry, "excerpt": h.text[:300]})
            for_model.append({**entry, "text": h.text[:800]})
        status = "used" if items else "empty"
        return {"status": status, "query": query, "items": items}, for_model

    async def _remember(
        self,
        company_id: uuid.UUID,
        analysis_id: uuid.UUID,
        gaps: ValidGapAnalysis,
        recommendations: list[dict[str, Any]],
        log: Any,
    ) -> dict[str, Any]:
        if self._memory is None:
            return {"status": "skipped", "reason": "memory_not_configured"}
        try:
            memory = await CompanyMemory.open(self._db, self._memory, self._settings, company_id)
            receipt = await memory.retain(
                analysis_items(company_id, analysis_id, gaps.summary, gaps.gaps, recommendations),
                category=KIND_ANALYSIS_SUMMARY,
                entity_type="gap_analysis",
                entity_id=analysis_id,
                document_id=f"analysis-{analysis_id}",
            )
        except MemoryProviderError as exc:
            return {"status": "failed", "message": exc.message}
        except Exception:
            log.exception("analysis_memory_retain_failed")
            return {"status": "failed", "message": "Saving to memory failed (internal error)."}
        return {"status": "retained", "items": receipt.items}

    # --- Persistence --------------------------------------------------------------------

    async def _save_snapshots(
        self,
        company_id: uuid.UUID,
        run_id: uuid.UUID | None,
        pack: EvidencePack,
        extraction: dict[str, ExtractionResult],
    ) -> None:
        rows: list[dict[str, Any]] = []
        for alias, res in extraction.items():
            competitor_id = pack.subjects[alias].competitor_id
            if competitor_id is None:  # snapshots are per competitor; SELF feeds the analysis
                continue
            for o in res.accepted:
                rows.append(
                    {
                        "company_id": company_id,
                        "competitor_id": competitor_id,
                        "research_run_id": run_id,
                        "dimension": o.dimension,
                        "metric_key": o.metric_key,
                        "value": o.as_value(),
                        "normalized_score": o.normalized,
                        "is_available": True,
                        "evidence_ids": [e.id for e in o.evidence],
                    }
                )
            for dim in res.unavailable:  # reasons are kept in the analysis stats
                rows.append(
                    {
                        "company_id": company_id,
                        "competitor_id": competitor_id,
                        "research_run_id": run_id,
                        "dimension": dim,
                        "metric_key": "coverage",
                        "value": None,
                        "normalized_score": None,
                        "is_available": False,
                        "evidence_ids": [],
                    }
                )
        if not rows:
            return
        async with self._db.service_session() as sess:
            await sess.execute(insert(CompetitorSnapshot), rows)

    async def _save_recommendations(
        self, company_id: uuid.UUID, analysis_id: uuid.UUID, drafts: list[Any]
    ) -> list[dict[str, Any]]:
        if not drafts:
            return []
        async with self._db.service_session() as sess:
            saved = (
                await sess.scalars(
                    insert(Recommendation)
                    .values(
                        [
                            {
                                **{k: v for k, v in d.values.items() if k != "metadata"},
                                "metadata_": d.values["metadata"],
                                "company_id": company_id,
                                "gap_analysis_id": analysis_id,
                                "source": "ai",
                            }
                            for d in drafts
                        ]
                    )
                    .returning(Recommendation)
                )
            ).all()
            return [
                {
                    "id": r.id,
                    "title": r.title,
                    "description": r.description,
                    "status": r.status.value,
                    "priority_score": r.priority_score,
                    "expected_impact": r.expected_impact,
                    "feasibility": r.feasibility,
                    "evidence_confidence": r.evidence_confidence,
                    "strategic_fit": r.strategic_fit,
                }
                for r in saved
            ]

    async def _update(self, analysis_id: uuid.UUID, company_id: uuid.UUID, **values: Any) -> None:
        try:
            async with self._db.service_session() as sess:
                await sess.execute(
                    update(GapAnalysis)
                    .where(GapAnalysis.id == analysis_id, GapAnalysis.company_id == company_id)
                    .values(**values)
                )
        except Exception:
            logger.exception("analysis_update_failed", gap_analysis_id=str(analysis_id))

    async def _finish_failed(
        self,
        analysis_id: uuid.UUID,
        company_id: uuid.UUID,
        stats: dict[str, Any],
        message: str,
        **extra: Any,
    ) -> None:
        stats["llm"] = dict(self._usage)
        await self._update(
            analysis_id,
            company_id,
            status=RunStatus.FAILED,
            error_message=message,
            stats=stats,
            model=self._model,
            completed_at=datetime.now(UTC),
            **extra,
        )


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
