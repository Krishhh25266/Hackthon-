"""CompanyMemory: the single entry point to memory, bound to one company.

Isolation, in three layers:
  1. Callers obtain a CompanyMemory only for a company they have authorized
     (API: membership check; background jobs: the company that owns the row).
  2. The bank ID is derived from that company's UUID and must match the ID stored
     on the company row; anything else is refused.
  3. Every stored memory carries the company's tag and ID; recalled memories with
     another company's markers are dropped, and a reflection that cites one is
     refused. Either case is logged as an isolation violation.

Every operation is audited in ``memory_events`` (outcome, latency, counts; no content).
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

import structlog
from sqlalchemy import insert, select, update

from app.core.config import Settings
from app.core.exceptions import AppError, NotFoundError
from app.db.database import Database
from app.db.models import Company, MemoryEvent, MemoryOperation
from app.integrations.memory.types import (
    FactType,
    MemoryHit,
    MemoryItem,
    MemoryProvider,
    MemoryProviderError,
    RecallBudget,
    Reflection,
    RetainReceipt,
)
from app.memory.banks import bank_id_for, belongs_to_other_company, company_tag, kind_tag

logger = structlog.get_logger(__name__)
T = TypeVar("T")

REFLECT_MISSION = (
    "You are the competitive-intelligence memory of one company. Answer only from "
    "this company's stored memories. Keep facts the company supplied, unverified web "
    "research (attribute it to its source), estimates and hypotheses clearly apart. "
    "When the memories do not contain the answer, say the information is unavailable; "
    "never invent figures, dates or sources."
)
RETAIN_MISSION = (
    "Extract facts about the company, its competitors, markets, pricing, products, "
    "customers and the outcomes of business actions. Keep who said it and when: web "
    "research is a claim by its source, not an established fact."
)
REFLECT_CONTEXT = (
    "Answer for the company's team. Mark which statements come from the company's own "
    "data, which from unverified web research, and which are your interpretation. "
    "If the stored memories do not answer the question, say so."
)


class MemoryIsolationError(AppError):
    """A bank or memory did not belong to the company in scope. The operation is
    refused; this indicates misconfiguration or a bug, never a user error."""

    code = "memory_isolation_error"


class CompanyMemory:
    def __init__(
        self, db: Database, provider: MemoryProvider, company_id: uuid.UUID, bank_id: str
    ) -> None:
        self._db = db
        self._provider = provider
        self.company_id = company_id
        self.bank_id = bank_id
        self._log = logger.bind(company_id=str(company_id))

    # --- Opening ----------------------------------------------------------------------

    @classmethod
    async def open(
        cls, db: Database, provider: MemoryProvider, settings: Settings, company_id: uuid.UUID
    ) -> CompanyMemory:
        """Return the company's memory, provisioning its bank on first use."""
        expected = bank_id_for(settings.hindsight_bank_prefix, company_id)
        async with db.service_session() as s:
            company = await s.get(Company, company_id)
            if company is None:
                raise NotFoundError("Company not found.")
            stored, name, industry, country = (
                company.memory_bank_id,
                company.name,
                company.industry,
                company.country,
            )
        if stored is not None and stored != expected:
            logger.error("memory_bank_mismatch", company_id=str(company_id), stored_prefix_ok=False)
            raise MemoryIsolationError(
                "This company's memory bank belongs to a different configuration."
            )
        memory = cls(db, provider, company_id, expected)
        if stored is None:
            await memory._provision(name, industry, country)
        return memory

    def _bank_profile(self, name: str, industry: str, country: str | None) -> dict[str, str]:
        where = f" based in {country}" if country else ""
        return {
            "reflect_mission": REFLECT_MISSION,
            "retain_mission": RETAIN_MISSION,
            "background": f"Memory bank of {name}, a {industry} company{where}.",
        }

    async def _provision(self, name: str, industry: str, country: str | None) -> None:
        profile = self._bank_profile(name, industry, country)
        await self._audited(
            MemoryOperation.PROVISION,
            lambda: self._provider.ensure_bank(self.bank_id, **profile),
        )
        async with self._db.service_session() as s:
            await s.execute(
                update(Company)
                .where(Company.id == self.company_id, Company.memory_bank_id.is_(None))
                .values(memory_bank_id=self.bank_id)
            )
        self._log.info("memory_bank_provisioned")

    async def _reprovision(self) -> None:
        """The bank vanished on the server (e.g. a reset): recreate it, same ID."""
        async with self._db.service_session() as s:
            row = (
                await s.execute(
                    select(Company.name, Company.industry, Company.country).where(
                        Company.id == self.company_id
                    )
                )
            ).one()
        await self._provider.ensure_bank(self.bank_id, **self._bank_profile(*row))
        self._log.warning("memory_bank_recreated")

    # --- Operations -------------------------------------------------------------------

    async def retain(
        self,
        items: list[MemoryItem],
        *,
        category: str,
        entity_type: str | None = None,
        entity_id: uuid.UUID | None = None,
        document_id: str | None = None,
    ) -> RetainReceipt:
        own = company_tag(self.company_id)
        for item in items:  # an item for another company must never reach this bank
            if own not in item.tags or item.metadata.get("company_id") != str(self.company_id):
                raise MemoryIsolationError("Refused to store a memory not marked for this company.")
        receipt = await self._audited(
            MemoryOperation.RETAIN,
            lambda: self._provider.retain(self.bank_id, items, document_id=document_id),
            category=category,
            entity_type=entity_type,
            entity_id=entity_id,
            describe=lambda r: {
                "items": r.items,
                "async": r.processed_async,
                "operation_ids": r.operation_ids[:20],
            },
        )
        return receipt

    async def confirm(self, receipt: RetainReceipt, *, timeout_seconds: float) -> str:
        """Wait for an asynchronous retain to finish. Returns "stored" (every operation
        completed), "failed" (one failed), "pending" (still running at the deadline) or
        "unknown" (status could not be read). Checking status is free on Hindsight Cloud."""
        if not receipt.operation_ids:
            return "stored" if not receipt.processed_async else "unknown"
        if timeout_seconds <= 0:
            return "pending"
        deadline = time.monotonic() + timeout_seconds
        remaining = set(receipt.operation_ids)
        delay = 1.0
        while remaining:
            for op in sorted(remaining):
                try:
                    status = await self._provider.operation_status(self.bank_id, op)
                except MemoryProviderError:
                    return "unknown"
                if status == "failed":
                    return "failed"
                if status == "completed":
                    remaining.discard(op)
            if not remaining:
                return "stored"
            if time.monotonic() + delay > deadline:
                return "pending"
            await asyncio.sleep(delay)
            delay = min(delay * 1.5, 5.0)
        return "stored"

    async def recall(
        self,
        query: str,
        *,
        kinds: list[str] | None = None,
        max_tokens: int = 4096,
        budget: RecallBudget = "mid",
        types: list[FactType] | None = None,
    ) -> list[MemoryHit]:
        tags = [kind_tag(k) for k in kinds] if kinds else None
        hits = await self._audited(
            MemoryOperation.RECALL,
            lambda: self._provider.recall(
                self.bank_id, query, tags=tags, max_tokens=max_tokens, budget=budget, types=types
            ),
            category=",".join(kinds) if kinds else None,
            describe=lambda r: {"results": len(r), "query_chars": len(query)},
        )
        return self._only_own(hits)

    async def reflect(
        self, query: str, *, kinds: list[str] | None = None, budget: RecallBudget = "low"
    ) -> Reflection:
        tags = [kind_tag(k) for k in kinds] if kinds else None
        reflection = await self._audited(
            MemoryOperation.REFLECT,
            lambda: self._provider.reflect(
                self.bank_id, query, context=REFLECT_CONTEXT, budget=budget, tags=tags
            ),
            category=",".join(kinds) if kinds else None,
            describe=lambda r: {"based_on": len(r.based_on), "query_chars": len(query)},
        )
        if len(self._only_own(reflection.based_on)) != len(reflection.based_on):
            raise MemoryIsolationError(
                "The memory answer cited data from outside this company and was withheld."
            )
        return reflection

    def _only_own(self, hits: list[MemoryHit]) -> list[MemoryHit]:
        kept = [
            h for h in hits if not belongs_to_other_company(h.tags, h.metadata, self.company_id)
        ]
        if len(kept) != len(hits):
            self._log.error("memory_isolation_violation", dropped=len(hits) - len(kept))
        return kept

    # --- Plumbing ---------------------------------------------------------------------

    async def _audited(
        self,
        operation: MemoryOperation,
        call: Callable[[], Awaitable[T]],
        *,
        category: str | None = None,
        entity_type: str | None = None,
        entity_id: uuid.UUID | None = None,
        describe: Callable[[T], dict[str, Any]] | None = None,
    ) -> T:
        started = time.perf_counter()
        try:
            try:
                result = await call()
            except MemoryProviderError as exc:
                if not exc.bank_missing or operation is MemoryOperation.PROVISION:
                    raise
                await self._reprovision()
                result = await call()
        except MemoryProviderError as exc:
            await self._record(
                operation,
                "failed",
                started,
                category,
                entity_type,
                entity_id,
                {"status": exc.status, "retryable": exc.retryable},
                exc.message,
            )
            raise
        await self._record(
            operation,
            "succeeded",
            started,
            category,
            entity_type,
            entity_id,
            describe(result) if describe else {},
            None,
        )
        return result

    async def _record(
        self,
        operation: MemoryOperation,
        status: str,
        started: float,
        category: str | None,
        entity_type: str | None,
        entity_id: uuid.UUID | None,
        metadata: dict[str, Any],
        error: str | None,
    ) -> None:
        await record_event(
            self._db,
            self.company_id,
            operation,
            status,
            latency_ms=int((time.perf_counter() - started) * 1000),
            category=category,
            entity_type=entity_type,
            entity_id=entity_id,
            metadata=metadata,
            error=error,
        )


async def record_event(
    db: Database,
    company_id: uuid.UUID,
    operation: MemoryOperation,
    status: str,
    *,
    latency_ms: int | None = None,
    category: str | None = None,
    entity_type: str | None = None,
    entity_id: uuid.UUID | None = None,
    metadata: dict[str, Any] | None = None,
    error: str | None = None,
) -> None:
    """Write an audit row. Auditing never breaks the operation it describes."""
    try:
        async with db.service_session() as s:
            await s.execute(
                insert(MemoryEvent).values(
                    company_id=company_id,
                    operation=operation,
                    status=status,
                    memory_category=category[:100] if category else None,
                    entity_type=entity_type,
                    entity_id=entity_id,
                    latency_ms=latency_ms,
                    error_message=error,
                    metadata_=metadata or {},
                )
            )
    except Exception:
        logger.exception("memory_event_write_failed", company_id=str(company_id))
