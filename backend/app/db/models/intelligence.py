"""ORM mappings for benchmarks, gap analyses and recommendations (Phase 6)."""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Text, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models.base import Base
from app.db.models.research import RunStatus, _pg_enum


class RecommendationStatus(enum.StrEnum):
    PROPOSED = "proposed"
    ACCEPTED = "accepted"
    PLANNED = "planned"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    REJECTED = "rejected"
    PAUSED = "paused"


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )


class CompetitorSnapshot(Base):
    __tablename__ = "competitor_snapshots"

    id: Mapped[uuid.UUID] = _uuid_pk()
    company_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    competitor_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    research_run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    dimension: Mapped[str] = mapped_column(Text)
    metric_key: Mapped[str] = mapped_column(Text)
    value: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB(none_as_null=True)  # None must be SQL NULL: the table checks "value is null"
    )
    normalized_score: Mapped[Decimal | None]
    is_available: Mapped[bool]
    evidence_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), server_default=text("'{}'")
    )
    observed_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class GapAnalysis(Base):
    __tablename__ = "gap_analyses"

    id: Mapped[uuid.UUID] = _uuid_pk()
    company_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    research_run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    status: Mapped[RunStatus] = mapped_column(_pg_enum(RunStatus, "run_status"))
    framework: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'"))
    comparisons: Mapped[list[Any]] = mapped_column(JSONB, server_default=text("'[]'"))
    gaps: Mapped[list[Any]] = mapped_column(JSONB, server_default=text("'[]'"))
    opportunities: Mapped[list[Any]] = mapped_column(JSONB, server_default=text("'[]'"))
    summary: Mapped[str | None] = mapped_column(Text)
    evidence_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), server_default=text("'{}'")
    )
    memory_context: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'"))
    model: Mapped[str | None] = mapped_column(Text)
    error_message: Mapped[str | None] = mapped_column(Text)
    requested_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    stats: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'"))
    started_at: Mapped[datetime | None]
    completed_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class Recommendation(Base):
    __tablename__ = "recommendations"

    id: Mapped[uuid.UUID] = _uuid_pk()
    company_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    gap_analysis_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    title: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text)
    rationale: Mapped[str | None] = mapped_column(Text)
    opportunity: Mapped[str | None] = mapped_column(Text)
    recommended_actions: Mapped[list[Any]] = mapped_column(JSONB, server_default=text("'[]'"))
    expected_business_impact: Mapped[str | None] = mapped_column(Text)
    implementation_difficulty: Mapped[str | None] = mapped_column(Text)
    time_horizon: Mapped[str | None] = mapped_column(Text)
    required_resources: Mapped[list[Any]] = mapped_column(JSONB, server_default=text("'[]'"))
    success_metrics: Mapped[list[Any]] = mapped_column(JSONB, server_default=text("'[]'"))
    expected_impact: Mapped[Decimal | None]
    feasibility: Mapped[Decimal | None]
    evidence_confidence: Mapped[Decimal | None]
    strategic_fit: Mapped[Decimal | None]
    # Computed by a database trigger from the four factors; never written by the app.
    priority_score: Mapped[Decimal | None]
    scoring_weights: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'"))
    evidence_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), server_default=text("'{}'")
    )
    source: Mapped[str] = mapped_column(Text, server_default=text("'ai'"))
    status: Mapped[RecommendationStatus] = mapped_column(
        _pg_enum(RecommendationStatus, "recommendation_status"),
        server_default=text("'proposed'"),
    )
    metadata_: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, server_default=text("'{}'")
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
