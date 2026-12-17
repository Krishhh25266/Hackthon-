from __future__ import annotations

import uuid
from datetime import datetime
from typing import Self

from pydantic import Field, model_validator

from app.db.models import CompetitorRelationship
from app.schemas.common import InputModel, OutputModel, WebUrl, reject_explicit_nulls


class CompetitorCreate(InputModel):
    name: str = Field(min_length=1, max_length=200)
    website: WebUrl | None = None
    industry: str | None = Field(default=None, max_length=120)
    description: str | None = Field(default=None, max_length=5000)
    relationship_type: CompetitorRelationship = CompetitorRelationship.DIRECT
    geographic_market: str | None = Field(default=None, max_length=200)
    product_category: str | None = Field(default=None, max_length=200)


class CompetitorUpdate(InputModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    website: WebUrl | None = None
    industry: str | None = Field(default=None, max_length=120)
    description: str | None = Field(default=None, max_length=5000)
    relationship_type: CompetitorRelationship | None = None
    geographic_market: str | None = Field(default=None, max_length=200)
    product_category: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def _no_null_required(self) -> Self:
        reject_explicit_nulls(self, {"name", "relationship_type"})
        return self


class CompetitorOut(OutputModel):
    id: uuid.UUID
    company_id: uuid.UUID
    name: str
    website: str | None
    industry: str | None
    description: str | None
    relationship_type: CompetitorRelationship
    geographic_market: str | None
    product_category: str | None
    created_at: datetime
    updated_at: datetime
