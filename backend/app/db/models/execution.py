"""ORM mappings for execution tracking (Phase 7): recommendation history, business
actions and measured outcomes."""

from __future__ import annotations

import enum
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Text, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models.base import Base
from app.db.models.intelligence import RecommendationStatus
from app.db.models.research import _pg_enum


class ActionStatus(enum.StrEnum):
    PLANNED = "planned"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"


class AttributionLevel(enum.StrEnum):
    """How confidently an outcome can be attributed to the work. An improvement that
    follows an action is not, by itself, evidence that the action caused it."""

    UNKNOWN = "unknown"
    CORRELATION = "correlation"
    DEMONSTRATED_CAUSATION = "demonstrated_causation"


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )


class RecommendationEvent(Base):
    """Written only by a database trigger when a recommendation's status changes."""

    __tablename__ = "recommendation_events"

    id: Mapped[uuid.UUID] = _uuid_pk()
    company_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    recommendation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    from_status: Mapped[RecommendationStatus] = mapped_column(
        _pg_enum(RecommendationStatus, "recommendation_status")
    )
    to_status: Mapped[RecommendationStatus] = mapped_column(
        _pg_enum(RecommendationStatus, "recommendation_status")
    )
    note: Mapped[str | None] = mapped_column(Text)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    actor_kind: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class BusinessAction(Base):
    __tablename__ = "business_actions"

    id: Mapped[uuid.UUID] = _uuid_pk()
    company_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    recommendation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    title: Mapped[str] = mapped_column(Text)
    status: Mapped[ActionStatus] = mapped_column(
        _pg_enum(ActionStatus, "action_status"), server_default=text("'planned'")
    )
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    owner_name: Mapped[str | None] = mapped_column(Text)
    start_date: Mapped[date | None]
    target_completion_date: Mapped[date | None]
    actual_completion_date: Mapped[date | None]
    implementation_notes: Mapped[str | None] = mapped_column(Text)
    expected_outcome: Mapped[str | None] = mapped_column(Text)
    actual_outcome: Mapped[str | None] = mapped_column(Text)
    supporting_metrics: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class Outcome(Base):
    __tablename__ = "outcomes"

    id: Mapped[uuid.UUID] = _uuid_pk()
    company_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    recommendation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    action_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    metric_name: Mapped[str] = mapped_column(Text)
    metric_definition: Mapped[str | None] = mapped_column(Text)
    unit: Mapped[str | None] = mapped_column(Text)
    baseline_value: Mapped[Decimal | None]
    baseline_period_start: Mapped[date | None]
    baseline_period_end: Mapped[date | None]
    observed_value: Mapped[Decimal]
    period_start: Mapped[date]
    period_end: Mapped[date]
    source: Mapped[str] = mapped_column(Text)
    attribution: Mapped[AttributionLevel] = mapped_column(
        _pg_enum(AttributionLevel, "attribution_level"), server_default=text("'unknown'")
    )
    notes: Mapped[str | None] = mapped_column(Text)
    # Set by the database to the inserting user (column default auth.uid()).
    recorded_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), server_default=text("auth.uid()")
    )
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
