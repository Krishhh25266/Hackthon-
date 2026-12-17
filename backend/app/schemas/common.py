"""Shared response schemas."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    TypeAdapter,
    WithJsonSchema,
)


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = {}
    request_id: str | None = None


class ErrorResponse(BaseModel):
    error: ErrorDetail


class HealthResponse(BaseModel):
    status: Literal["ok"]
    service: str
    version: str
    environment: str


class ReadinessResponse(BaseModel):
    status: Literal["ready", "degraded", "unavailable"]
    integrations: dict[str, bool]
    checks: dict[str, Literal["ok", "failed", "not_configured"]]


# --- Inputs & pagination ---------------------------------------------------------


class InputModel(BaseModel):
    """Base for request bodies: unknown fields are rejected, strings are trimmed."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class OutputModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class Page[T](BaseModel):
    items: list[T]
    total: int
    limit: int
    offset: int


class PageParams(BaseModel):
    limit: int = Field(default=50, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=100_000)


_http_url = TypeAdapter(HttpUrl)


def _validate_web_url(value: str) -> str:
    return str(_http_url.validate_python(value))


WebUrl = Annotated[
    str,
    Field(max_length=2048),
    AfterValidator(_validate_web_url),
    WithJsonSchema({"type": "string", "format": "uri", "maxLength": 2048}),
]


def reject_explicit_nulls(model: BaseModel, fields: set[str]) -> None:
    """For PATCH bodies: omitting a field leaves it unchanged, but sending null for a
    required column is an error rather than a silent wipe."""
    bad = sorted(f for f in fields & model.model_fields_set if getattr(model, f) is None)
    if bad:
        raise ValueError(f"These fields cannot be null: {', '.join(bad)}")
