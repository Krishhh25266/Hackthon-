from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import Field

from app.db.models import RecommendationStatus, RunStatus
from app.schemas.common import InputModel, OutputModel


class AnalysisRequest(InputModel):
    research_run_id: uuid.UUID | None = Field(
        default=None, description="Defaults to the latest completed research run."
    )
    max_recommendations: int = Field(default=5, ge=1, le=10)


class AnalysisSummaryOut(OutputModel):
    id: uuid.UUID
    company_id: uuid.UUID
    research_run_id: uuid.UUID | None
    status: RunStatus
    summary: str | None
    model: str | None
    error_message: str | None
    stats: dict[str, Any]
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime


class AnalysisOut(AnalysisSummaryOut):
    framework: dict[str, Any]
    comparisons: list[Any]
    gaps: list[Any]
    opportunities: list[Any]
    evidence_ids: list[uuid.UUID]
    memory_context: dict[str, Any]
    notice: str = (
        "AI analysis of unverified web evidence. Comparisons, gaps and opportunities are "
        "interpretations or hypotheses (see statement_type), each with its cited evidence."
    )


class RecommendationOut(OutputModel):
    id: uuid.UUID
    company_id: uuid.UUID
    gap_analysis_id: uuid.UUID | None
    title: str
    description: str
    rationale: str | None
    opportunity: str | None
    recommended_actions: list[Any]
    expected_business_impact: str | None
    implementation_difficulty: str | None
    time_horizon: str | None
    required_resources: list[Any]
    success_metrics: list[Any]
    expected_impact: Decimal | None
    feasibility: Decimal | None
    evidence_confidence: Decimal | None
    strategic_fit: Decimal | None
    priority_score: Decimal | None
    scoring_weights: dict[str, Any]
    evidence_ids: list[uuid.UUID]
    source: str
    status: RecommendationStatus
    metadata: dict[str, Any] = Field(validation_alias="metadata_")
    created_at: datetime
    updated_at: datetime


class BenchmarkCell(OutputModel):
    metric_key: str
    available: bool
    value: dict[str, Any] | None
    normalized_score: Decimal | None
    evidence_ids: list[uuid.UUID]
    observed_at: datetime
    research_run_id: uuid.UUID | None


class BenchmarkRow(OutputModel):
    competitor_id: uuid.UUID
    competitor_name: str
    dimensions: dict[str, list[BenchmarkCell]]


class BenchmarksOut(OutputModel):
    dimensions: list[str]
    competitors: list[BenchmarkRow]
    notice: str = (
        "Values are extracted from unverified web evidence and must quote it; a missing "
        "dimension means no usable evidence was found, not a zero."
    )
