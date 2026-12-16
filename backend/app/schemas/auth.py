from __future__ import annotations

import uuid

from pydantic import BaseModel

from app.db.models import MemberRole


class MembershipOut(BaseModel):
    company_id: uuid.UUID
    company_name: str
    role: MemberRole


class MeResponse(BaseModel):
    id: uuid.UUID
    email: str | None
    memberships: list[MembershipOut]
