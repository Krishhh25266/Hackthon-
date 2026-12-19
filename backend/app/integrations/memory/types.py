"""Provider-neutral memory types. The rest of the app depends on these, never on
the Hindsight SDK directly."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol

from app.core.exceptions import ExternalServiceError

RecallBudget = Literal["low", "mid", "high"]
FactType = Literal["world", "experience", "observation"]


@dataclass(frozen=True, slots=True)
class MemoryItem:
    content: str
    tags: list[str]
    metadata: dict[str, str] = field(default_factory=dict)
    context: str | None = None
    timestamp: datetime | None = None
    document_id: str | None = None
    # "replace" overwrites an earlier document with the same ID (profiles); None keeps
    # the server default.
    update_mode: str | None = None


@dataclass(frozen=True, slots=True)
class RetainReceipt:
    items: int
    processed_async: bool
    operation_ids: list[str]


@dataclass(frozen=True, slots=True)
class MemoryHit:
    id: str | None
    text: str
    type: str | None
    tags: list[str]
    metadata: dict[str, str]
    context: str | None = None
    document_id: str | None = None
    occurred_start: str | None = None
    occurred_end: str | None = None
    mentioned_at: str | None = None


@dataclass(frozen=True, slots=True)
class Reflection:
    text: str
    based_on: list[MemoryHit]


class MemoryProviderError(ExternalServiceError):
    """A memory-service call failed. ``message`` is safe to show users; raw provider
    errors are logged, never returned."""

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        retryable: bool = False,
        bank_missing: bool = False,
    ) -> None:
        super().__init__(message, details={"integration": "hindsight"})
        self.status = status
        self.retryable = retryable
        self.bank_missing = bank_missing


class MemoryProvider(Protocol):
    async def ensure_bank(
        self, bank_id: str, *, reflect_mission: str, retain_mission: str, background: str
    ) -> None: ...

    async def retain(
        self, bank_id: str, items: list[MemoryItem], *, document_id: str | None = None
    ) -> RetainReceipt: ...

    async def recall(
        self,
        bank_id: str,
        query: str,
        *,
        tags: list[str] | None,
        max_tokens: int,
        budget: RecallBudget,
        types: list[FactType] | None,
    ) -> list[MemoryHit]: ...

    async def reflect(
        self,
        bank_id: str,
        query: str,
        *,
        context: str,
        budget: RecallBudget,
        tags: list[str] | None,
    ) -> Reflection: ...

    async def delete_bank(self, bank_id: str) -> None: ...

    async def operation_status(self, bank_id: str, operation_id: str) -> str:
        """Status of an asynchronous retain: "pending", "completed", "failed", …"""
        ...

    async def health(self) -> bool:
        """Is the service up? Unauthenticated; costs nothing."""
        ...

    async def check_access(self) -> None:
        """Are the backend's credentials accepted? Raises MemoryProviderError if not.
        Uses a free, read-only call."""
        ...

    async def close(self) -> None: ...
