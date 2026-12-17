from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import Field

from app.memory.records import KINDS
from app.schemas.common import InputModel, OutputModel

MemoryKind = Literal[
    "company_profile",
    "research_evidence",
    "research_run_summary",
    "user_note",
    "analysis_summary",
    "recommendation",
    "recommendation_decision",
    "action_update",
    "outcome",
]
assert set(MemoryKind.__args__) == set(KINDS)  # type: ignore[attr-defined]  # noqa: S101
Provenance = Literal[
    "user_provided",
    "unverified_research",
    "system_record",
    "ai_interpretation",
    "memory_synthesis",
    "unknown",
]
Budget = Literal["low", "mid", "high"]


class RecallRequest(InputModel):
    query: str = Field(min_length=2, max_length=1000)
    kinds: list[MemoryKind] | None = Field(default=None, max_length=9)
    types: list[Literal["world", "experience", "observation"]] | None = Field(
        default=None, max_length=3
    )
    budget: Budget = "mid"
    max_tokens: int = Field(default=2048, ge=256, le=8192)


class ReflectRequest(InputModel):
    query: str = Field(min_length=2, max_length=1000)
    kinds: list[MemoryKind] | None = Field(default=None, max_length=9)
    budget: Budget = "low"


class NoteRequest(InputModel):
    text: str = Field(min_length=3, max_length=4000)
    topic: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9_-]{0,59}$")


class MemoryOut(OutputModel):
    id: str | None
    text: str
    fact_type: str | None = Field(description="world, experience or observation (server's label)")
    kind: str | None
    provenance: Provenance = Field(
        description="How to read this memory: user_provided, unverified_research "
        "(a source's claim, not a verified fact), system_record, ai_interpretation "
        "(an earlier AI analysis or recommendation), or memory_synthesis "
        "(consolidated by the memory service)."
    )
    source_url: str | None = None
    evidence_id: uuid.UUID | None = None
    occurred_start: str | None = None
    mentioned_at: str | None = None
    metadata: dict[str, str]


class RecallOut(OutputModel):
    results: list[MemoryOut]
    count: int


class ReflectOut(OutputModel):
    answer: str
    answer_type: Literal["interpretation"] = "interpretation"
    notice: str = (
        "AI-generated synthesis of this company's stored memories. It is an "
        "interpretation, not verified fact; check the cited memories and their sources."
    )
    based_on: list[MemoryOut]


class NoteOut(OutputModel):
    stored: bool
    items: int
    processed_async: bool


class MemoryStatusOut(OutputModel):
    configured: bool
    provisioned: bool
    events_last_30_days: dict[str, dict[str, int]]


class MemoryEventOut(OutputModel):
    id: uuid.UUID
    operation: str
    status: str
    memory_category: str | None
    entity_type: str | None
    entity_id: uuid.UUID | None
    latency_ms: int | None
    error_message: str | None
    metadata: dict[str, Any] = Field(validation_alias="metadata_")
    created_at: datetime
