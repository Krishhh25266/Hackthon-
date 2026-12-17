"""Structured-output schemas the model must fill. No numeric bounds here (not all
strict-mode providers accept them); values are validated and clamped afterwards."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.research.plan import ResearchCategory

Dimension = Literal[tuple(c.value for c in ResearchCategory)]  # type: ignore[valid-type]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- 1. Benchmark extraction -----------------------------------------------------------


class Observation(_Strict):
    dimension: Dimension
    metric_key: str  # snake_case, e.g. "basic_plan_monthly_price"
    value_text: str | None  # None = not stated in the evidence
    value_number: float | None
    unit: str | None  # e.g. "USD/month", "rating_out_of_5", "percent"
    claim_type: Literal["fact", "estimate", "interpretation"]
    evidence_ids: list[str]
    supporting_quote: str | None  # verbatim span from one of the cited excerpts


class UnavailableDimension(_Strict):
    dimension: Dimension
    reason: str


class Extraction(_Strict):
    observations: list[Observation]
    unavailable: list[UnavailableDimension]


# --- 2. Gap analysis -------------------------------------------------------------------


class CompetitorPosition(_Strict):
    competitor_id: str
    position: str


class Comparison(_Strict):
    dimension: Dimension
    company_position: str
    competitor_positions: list[CompetitorPosition]
    data_available: Literal["sufficient", "partial", "none"]
    evidence_ids: list[str]


class Gap(_Strict):
    key: str  # "g1", "g2", …
    dimension: Dimension
    title: str
    description: str
    severity: Literal["low", "medium", "high"]
    statement_type: Literal["interpretation", "hypothesis"]
    competitor_ids: list[str]
    evidence_ids: list[str]


class Opportunity(_Strict):
    key: str  # "o1", …
    title: str
    description: str
    related_gap_keys: list[str]
    statement_type: Literal["interpretation", "hypothesis"]
    evidence_ids: list[str]


class MissingData(_Strict):
    dimension: Dimension
    description: str


class GapAnalysisOutput(_Strict):
    summary: str
    comparisons: list[Comparison]
    gaps: list[Gap]
    opportunities: list[Opportunity]
    unavailable_data: list[MissingData]


# --- 3. Strategy -----------------------------------------------------------------------


class RecommendationDraft(_Strict):
    title: str
    description: str
    rationale: str
    opportunity: str
    gap_keys: list[str]
    recommended_actions: list[str]
    expected_business_impact: str
    implementation_difficulty: Literal["low", "medium", "high"]
    time_horizon: Literal["0-3 months", "3-6 months", "6-12 months", "12+ months"]
    required_resources: list[str]
    success_metrics: list[str]
    expected_impact: int  # 0–100, model's estimate
    impact_reasoning: str
    feasibility: int  # 0–100, model's estimate
    feasibility_reasoning: str
    strategic_fit: int  # 0–100, model's estimate
    strategic_fit_reasoning: str
    evidence_ids: list[str]


class StrategyOutput(_Strict):
    recommendations: list[RecommendationDraft]
