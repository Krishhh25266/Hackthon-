from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Self

from pydantic import Field, model_validator

from app.schemas.common import InputModel, OutputModel


class MetricCreate(InputModel):
    metric_name: str = Field(min_length=1, max_length=200)
    metric_value: Decimal = Field(allow_inf_nan=False)
    unit: str | None = Field(default=None, max_length=50)
    period_start: date | None = None
    period_end: date | None = None
    source: str | None = Field(default=None, max_length=500)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _period_order(self) -> Self:
        if self.period_start and self.period_end and self.period_end < self.period_start:
            raise ValueError("period_end must not be before period_start")
        return self


class MetricBatchCreate(InputModel):
    metrics: list[MetricCreate] = Field(min_length=1, max_length=500)


class MetricOut(OutputModel):
    id: uuid.UUID
    company_id: uuid.UUID
    metric_name: str
    metric_value: Decimal
    unit: str | None
    period_start: date | None
    period_end: date | None
    source: str | None
    metadata: dict[str, Any] = Field(validation_alias="metadata_")
    created_at: datetime
