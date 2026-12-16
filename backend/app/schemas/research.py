from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import Field

from app.db.models import ClaimType, RunStatus, VerificationStatus
from app.research.plan import ResearchCategory
from app.schemas.common import InputModel, OutputModel


class ResearchRequest(InputModel):
    competitor_ids: list[uuid.UUID] | None = Field(
        default=None,
        max_length=50,
        description="Competitors to research. Omit for all of the company's competitors.",
    )
    categories: list[ResearchCategory] | None = Field(
        default=None,
        max_length=10,
        description="Override the categories chosen per competitor relationship and industry.",
    )
    include_own_company: bool = Field(
        default=True, description="Also research the company's own public reputation."
    )
    include_website_extraction: bool = Field(
        default=True, description="Extract each website with Firecrawl (needs FIRECRAWL_API_KEY)."
    )
    max_results_per_query: int = Field(default=5, ge=1, le=10)


class ResearchRunOut(OutputModel):
    id: uuid.UUID
    company_id: uuid.UUID
    status: RunStatus
    research_scope: dict[str, Any]
    stats: dict[str, Any]
    error_message: str | None
    requested_by: uuid.UUID | None
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime


class EvidenceOut(OutputModel):
    id: uuid.UUID
    company_id: uuid.UUID
    competitor_id: uuid.UUID | None
    research_run_id: uuid.UUID | None
    source_document_id: uuid.UUID | None
    category: str
    claim: str
    claim_type: ClaimType
    source_url: str | None
    source_title: str | None
    source_type: str | None
    publication_date: date | None
    collected_at: datetime
    geographic_context: str | None
    confidence: Decimal
    verification_status: VerificationStatus
    metadata: dict[str, Any] = Field(validation_alias="metadata_")
