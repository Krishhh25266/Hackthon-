from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Self

from pydantic import Field, model_validator

from app.db.models import MemberRole
from app.schemas.common import InputModel, OutputModel, WebUrl, reject_explicit_nulls
from app.schemas.competitor import CompetitorCreate

ShortText = Annotated[str, Field(min_length=1, max_length=200)]


class ProductService(InputModel):
    name: ShortText
    description: str | None = Field(default=None, max_length=2000)
    category: str | None = Field(default=None, max_length=200)


class CustomerSegment(InputModel):
    name: ShortText
    description: str | None = Field(default=None, max_length=2000)


class StrategicGoal(InputModel):
    goal: str = Field(min_length=1, max_length=500)
    target_metric: str | None = Field(default=None, max_length=200)
    time_horizon: str | None = Field(default=None, max_length=100)


class _CompanyFields(InputModel):
    description: str | None = Field(default=None, max_length=5000)
    website: WebUrl | None = None
    country: str | None = Field(default=None, max_length=120)
    operating_regions: list[ShortText] = Field(default_factory=list, max_length=100)
    business_model: str | None = Field(default=None, max_length=500)
    value_proposition: str | None = Field(default=None, max_length=2000)
    target_customers: list[CustomerSegment] = Field(default_factory=list, max_length=50)
    products_services: list[ProductService] = Field(default_factory=list, max_length=200)
    strategic_goals: list[StrategicGoal] = Field(default_factory=list, max_length=50)


class CompanyCreate(_CompanyFields):
    name: ShortText
    industry: str = Field(min_length=1, max_length=120)
    # Known competitors can be added during onboarding, in the same transaction.
    competitors: list[CompetitorCreate] = Field(default_factory=list, max_length=50)


class CompanyUpdate(InputModel):
    """Partial update: only fields present in the request are changed."""

    name: ShortText | None = None
    industry: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=5000)
    website: WebUrl | None = None
    country: str | None = Field(default=None, max_length=120)
    operating_regions: list[ShortText] | None = Field(default=None, max_length=100)
    business_model: str | None = Field(default=None, max_length=500)
    value_proposition: str | None = Field(default=None, max_length=2000)
    target_customers: list[CustomerSegment] | None = Field(default=None, max_length=50)
    products_services: list[ProductService] | None = Field(default=None, max_length=200)
    strategic_goals: list[StrategicGoal] | None = Field(default=None, max_length=50)

    @model_validator(mode="after")
    def _no_null_required(self) -> Self:
        reject_explicit_nulls(
            self,
            {
                "name",
                "industry",
                "operating_regions",
                "target_customers",
                "products_services",
                "strategic_goals",
            },
        )
        return self


class CompanyOut(OutputModel):
    id: uuid.UUID
    name: str
    industry: str
    description: str | None
    website: str | None
    country: str | None
    operating_regions: list[str]
    business_model: str | None
    value_proposition: str | None
    target_customers: list[CustomerSegment]
    products_services: list[ProductService]
    strategic_goals: list[StrategicGoal]
    memory_bank_id: str | None
    created_at: datetime
    updated_at: datetime


class CompanyWithRole(CompanyOut):
    my_role: MemberRole


class CompanyCreated(CompanyWithRole):
    competitor_ids: list[uuid.UUID]
