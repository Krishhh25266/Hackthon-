"""Memory use cases behind the API, plus company lifecycle hooks."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CompanyAccess
from app.core.config import Settings
from app.core.exceptions import ConfigurationError
from app.db.database import Database
from app.db.models import Company, Competitor, MemoryEvent, MemoryOperation
from app.integrations.memory.types import MemoryHit, MemoryItem, MemoryProvider
from app.memory.banks import bank_id_for, kind_of
from app.memory.gateway import CompanyMemory
from app.memory.records import (
    KIND_COMPANY_PROFILE,
    KIND_USER_NOTE,
    company_profile_items,
    note_item,
    provenance_for,
)
from app.schemas.common import Page
from app.schemas.memory import (
    MemoryEventOut,
    MemoryOut,
    MemoryStatusOut,
    NoteOut,
    NoteRequest,
    RecallOut,
    RecallRequest,
    ReflectOut,
    ReflectRequest,
)

logger = structlog.get_logger(__name__)


def require_memory(provider: MemoryProvider | None) -> MemoryProvider:
    if provider is None:
        raise ConfigurationError(
            "Memory is not configured (set HINDSIGHT_BASE_URL).",
            details={"integration": "hindsight"},
        )
    return provider


def _out(hit: MemoryHit) -> MemoryOut:
    kind = kind_of(hit.tags) or hit.metadata.get("kind")
    evidence_id = hit.metadata.get("evidence_id")
    try:
        evidence_uuid = uuid.UUID(evidence_id) if evidence_id else None
    except ValueError:
        evidence_uuid = None
    return MemoryOut(
        id=hit.id,
        text=hit.text,
        fact_type=hit.type,
        kind=kind,
        provenance=provenance_for(kind, hit.type),
        source_url=hit.metadata.get("source_url") or None,
        evidence_id=evidence_uuid,
        occurred_start=hit.occurred_start,
        mentioned_at=hit.mentioned_at,
        metadata=hit.metadata,
    )


class MemoryService:
    def __init__(self, db: Database, provider: MemoryProvider | None, settings: Settings) -> None:
        self._db = db
        self._provider = provider
        self._settings = settings

    async def _open(self, access: CompanyAccess) -> CompanyMemory:
        # access.company_id has passed the membership check; the bank follows from it.
        return await CompanyMemory.open(
            self._db, require_memory(self._provider), self._settings, access.company_id
        )

    async def recall(self, access: CompanyAccess, req: RecallRequest) -> RecallOut:
        memory = await self._open(access)
        hits = await memory.recall(
            req.query,
            kinds=list(req.kinds) if req.kinds else None,
            max_tokens=req.max_tokens,
            budget=req.budget,
            types=list(req.types) if req.types else None,
        )
        results = [_out(h) for h in hits]
        return RecallOut(results=results, count=len(results))

    async def reflect(self, access: CompanyAccess, req: ReflectRequest) -> ReflectOut:
        memory = await self._open(access)
        reflection = await memory.reflect(
            req.query, kinds=list(req.kinds) if req.kinds else None, budget=req.budget
        )
        return ReflectOut(answer=reflection.text, based_on=[_out(h) for h in reflection.based_on])

    async def add_note(self, access: CompanyAccess, req: NoteRequest) -> NoteOut:
        memory = await self._open(access)
        receipt = await memory.retain(
            [note_item(access.company_id, access.user.id, req.text, req.topic)],
            category=KIND_USER_NOTE,
            entity_type="user",
            entity_id=access.user.id,
        )
        return NoteOut(stored=True, items=receipt.items, processed_async=receipt.processed_async)

    async def status(self, session: AsyncSession, access: CompanyAccess) -> MemoryStatusOut:
        bank = await session.scalar(
            select(Company.memory_bank_id).where(Company.id == access.company_id)
        )
        since = datetime.now(UTC) - timedelta(days=30)
        rows = (
            await session.execute(
                select(MemoryEvent.operation, MemoryEvent.status, func.count())
                .where(MemoryEvent.company_id == access.company_id, MemoryEvent.created_at >= since)
                .group_by(MemoryEvent.operation, MemoryEvent.status)
            )
        ).all()
        counts: dict[str, dict[str, int]] = {}
        for op, st, n in rows:
            counts.setdefault(op.value, {})[st] = n
        return MemoryStatusOut(
            configured=self._provider is not None,
            provisioned=bank
            == bank_id_for(self._settings.hindsight_bank_prefix, access.company_id),
            events_last_30_days=counts,
        )

    @staticmethod
    async def list_events(
        session: AsyncSession,
        access: CompanyAccess,
        *,
        operation: MemoryOperation | None,
        limit: int,
        offset: int,
    ) -> Page[MemoryEventOut]:
        where = [MemoryEvent.company_id == access.company_id]
        if operation is not None:
            where.append(MemoryEvent.operation == operation)
        total = await session.scalar(select(func.count()).select_from(MemoryEvent).where(*where))
        rows = (
            await session.scalars(
                select(MemoryEvent)
                .where(*where)
                .order_by(MemoryEvent.created_at.desc(), MemoryEvent.id)
                .limit(limit)
                .offset(offset)
            )
        ).all()
        return Page(
            items=[MemoryEventOut.model_validate(r) for r in rows],
            total=total or 0,
            limit=limit,
            offset=offset,
        )


# --- Company lifecycle hooks (background tasks) -------------------------------------------


async def provision_company_memory(
    db: Database, provider: MemoryProvider, settings: Settings, company_id: uuid.UUID
) -> None:
    """After onboarding: create the bank and store the profile. Best effort; a failure
    is audited and the bank is created again on first use."""
    try:
        memory = await CompanyMemory.open(db, provider, settings, company_id)
        async with db.service_session() as s:
            company = await s.get(Company, company_id)
            competitors = (
                await s.scalars(select(Competitor).where(Competitor.company_id == company_id))
            ).all()
        if company is not None:
            await memory.retain(
                company_profile_items(company, competitors), category=KIND_COMPANY_PROFILE
            )
    except Exception as exc:
        logger.warning(
            "memory_provision_failed", company_id=str(company_id), error_type=type(exc).__name__
        )


async def delete_company_memory(provider: MemoryProvider, bank_id: str) -> None:
    """After a company is deleted: remove its bank. Logged only (its audit rows are
    deleted with the company)."""
    try:
        await provider.delete_bank(bank_id)
        logger.info("memory_bank_deleted")
    except Exception as exc:
        logger.error("memory_bank_delete_failed", error_type=type(exc).__name__)


async def retain_execution_memory(
    db: Database,
    provider: MemoryProvider,
    settings: Settings,
    company_id: uuid.UUID,
    items: list[MemoryItem],
    *,
    category: str,
    entity_type: str,
    entity_id: uuid.UUID,
) -> None:
    """After a decision, action update or outcome is committed: remember it. Best effort;
    failures are audited by CompanyMemory and never undo the recorded change."""
    try:
        memory = await CompanyMemory.open(db, provider, settings, company_id)
        await memory.retain(items, category=category, entity_type=entity_type, entity_id=entity_id)
    except Exception as exc:
        logger.warning(
            "execution_memory_failed",
            company_id=str(company_id),
            entity_type=entity_type,
            error_type=type(exc).__name__,
        )
