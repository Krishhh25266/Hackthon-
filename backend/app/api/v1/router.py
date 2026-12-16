"""Aggregates all /api/v1 routers. Endpoint groups are added phase by phase."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1 import me

api_router = APIRouter()
api_router.include_router(me.router)
