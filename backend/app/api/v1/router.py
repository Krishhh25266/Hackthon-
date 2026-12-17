"""Aggregates all /api/v1 routers. Endpoint groups are added phase by phase."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1 import (
    companies,
    competitors,
    execution,
    intelligence,
    me,
    members,
    memory,
    metrics,
    research,
)

api_router = APIRouter()
for module in (
    me,
    companies,
    members,
    competitors,
    metrics,
    research,
    memory,
    intelligence,
    execution,
):
    api_router.include_router(module.router)
