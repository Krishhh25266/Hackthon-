"""Request/response models for execution tracking (Phase 7)."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal, Self

from pydantic import Field, model_validator

from app.db.models import ActionStatus, AttributionLevel, RecommendationStatus
from app.schemas.common import InputModel, OutputModel, reject_explicit_nulls

MIN_ATTRIBUTION_NOTE = 20
_Metrics = dict[str, Any]


def _today() -> date:
    return datetime.now(UTC).date()


# --- Recommendation lifecycle -------------------------------------------------------------


class RecommendationStatusUpdate(InputModel):
    status: RecommendationStatus
    note: str | None = Field(
        default=None,
        max_length=2000,
        description="Why the decision was made. Required when rejecting; kept in the "
        "recommendation's history and in company memory.",
    )

    @model_validator(mode="after")
    def _reason_for_rejection(self) -> Self:
        if self.status == RecommendationStatus.REJECTED and not (self.note and len(self.note) >= 3):
            raise ValueError("A note explaining the rejection is required.")
        return self


class RecommendationEventOut(OutputModel):
    id: uuid.UUID
    recommendation_id: uuid.UUID
    from_status: RecommendationStatus
    to_status: RecommendationStatus
    note: str | None
    actor_id: uuid.UUID | None
    actor_kind: Literal["user", "system"]
    created_at: datetime


# --- Actions --------------------------------------------------------------------------------


class _ActionFields(InputModel):
    owner_user_id: uuid.UUID | None = Field(
        default=None, description="Must be a member of the company."
    )
    owner_name: str | None = Field(default=None, min_length=1, max_length=200)
    start_date: date | None = None
    target_completion_date: date | None = None
    implementation_notes: str | None = Field(default=None, max_length=10_000)
    expected_outcome: str | None = Field(default=None, max_length=5000)
    supporting_metrics: _Metrics | None = Field(
        default=None, description="Free-form metric references (JSON object)."
    )


class ActionCreate(_ActionFields):
    title: str = Field(min_length=1, max_length=300)

    @model_validator(mode="after")
    def _dates(self) -> Self:
        if self.start_date and self.target_completion_date:
            if self.target_completion_date < self.start_date:
                raise ValueError("target_completion_date cannot be before start_date.")
        return self


class ActionUpdate(_ActionFields):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    status: ActionStatus | None = None
    actual_completion_date: date | None = Field(
        default=None, description="Only for completed actions; defaults to today on completion."
    )
    actual_outcome: str | None = Field(default=None, max_length=5000)

    @model_validator(mode="after")
    def _no_null_required(self) -> Self:
        reject_explicit_nulls(self, {"title", "status", "supporting_metrics"})
        return self


class ActionOut(OutputModel):
    id: uuid.UUID
    company_id: uuid.UUID
    recommendation_id: uuid.UUID
    title: str
    status: ActionStatus
    owner_user_id: uuid.UUID | None
    owner_name: str | None
    start_date: date | None
    target_completion_date: date | None
    actual_completion_date: date | None
    implementation_notes: str | None
    expected_outcome: str | None
    actual_outcome: str | None
    supporting_metrics: _Metrics
    overdue: bool = Field(
        default=False, description="Open and past its target completion date (UTC)."
    )
    created_at: datetime
    updated_at: datetime


# --- Outcomes ------------------------------------------------------------------------------


class OutcomeCreate(InputModel):
    recommendation_id: uuid.UUID | None = None
    action_id: uuid.UUID | None = Field(
        default=None, description="If given, the recommendation defaults to the action's."
    )
    metric_name: str = Field(min_length=1, max_length=200)
    metric_definition: str | None = Field(default=None, max_length=2000)
    unit: str | None = Field(default=None, max_length=50)
    baseline_value: Decimal | None = Field(default=None, allow_inf_nan=False)
    baseline_period_start: date | None = None
    baseline_period_end: date | None = None
    observed_value: Decimal = Field(allow_inf_nan=False)
    period_start: date
    period_end: date
    source: str = Field(
        min_length=1,
        max_length=500,
        description="Where the number comes from (system, report, query).",
    )
    attribution: AttributionLevel = Field(
        default=AttributionLevel.UNKNOWN,
        description="unknown (default): no claim that the work caused the change. "
        "correlation / demonstrated_causation require notes explaining the basis.",
    )
    notes: str | None = Field(default=None, max_length=5000)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.period_end < self.period_start:
            raise ValueError("period_end cannot be before period_start.")
        # One day of slack for time zones; measurements cannot come from the future.
        if self.period_end > _today() + timedelta(days=1):
            raise ValueError("period_end is in the future; record outcomes once measured.")
        if self.baseline_value is not None and not (
            self.baseline_period_start and self.baseline_period_end
        ):
            raise ValueError("A baseline_value needs baseline_period_start and _end.")
        if self.baseline_period_start and self.baseline_period_end:
            if self.baseline_period_end < self.baseline_period_start:
                raise ValueError("baseline_period_end cannot be before baseline_period_start.")
        if self.baseline_period_end and self.baseline_period_end > self.period_start:
            raise ValueError("The baseline period must end before the measured period starts.")
        check_attribution(self.attribution, self.notes)
        return self


class OutcomeUpdate(InputModel):
    attribution: AttributionLevel | None = None
    notes: str | None = Field(default=None, max_length=5000)

    @model_validator(mode="after")
    def _no_null_attribution(self) -> Self:
        reject_explicit_nulls(self, {"attribution"})
        return self


def check_attribution(attribution: AttributionLevel, notes: str | None) -> None:
    if attribution != AttributionLevel.UNKNOWN and len(notes or "") < MIN_ATTRIBUTION_NOTE:
        raise ValueError(
            f"Attribution '{attribution.value}' needs notes (at least "
            f"{MIN_ATTRIBUTION_NOTE} characters) explaining how it was established."
        )


class OutcomeChange(OutputModel):
    absolute: Decimal | None
    percent: Decimal | None
    direction: Literal["increase", "decrease", "no_change"] | None


class OutcomeOut(OutputModel):
    id: uuid.UUID
    company_id: uuid.UUID
    recommendation_id: uuid.UUID | None
    action_id: uuid.UUID | None
    metric_name: str
    metric_definition: str | None
    unit: str | None
    baseline_value: Decimal | None
    baseline_period_start: date | None
    baseline_period_end: date | None
    observed_value: Decimal
    period_start: date
    period_end: date
    source: str
    attribution: AttributionLevel
    notes: str | None
    recorded_by: uuid.UUID | None
    change: OutcomeChange
    created_at: datetime
    updated_at: datetime
    notice: str = (
        "User-reported measurement. 'change' is arithmetic only: whether it is good "
        "depends on the metric, and it is not evidence that an action caused it unless "
        "attribution says so."
    )


# --- Summary --------------------------------------------------------------------------------


class OverdueAction(OutputModel):
    id: uuid.UUID
    recommendation_id: uuid.UUID
    title: str
    status: ActionStatus
    target_completion_date: date


class ExecutionSummaryOut(OutputModel):
    recommendations_by_status: dict[str, int]
    actions_by_status: dict[str, int]
    overdue_actions: list[OverdueAction]
    outcomes_total: int
    outcomes_by_attribution: dict[str, int]
    completed_without_outcome: int = Field(
        description="Completed recommendations with no measured outcome yet."
    )
