from __future__ import annotations

import uuid
from datetime import datetime

from app.db.models import MemberRole
from app.schemas.common import InputModel, OutputModel


class MemberAdd(InputModel):
    # Email invitations need Supabase's admin API; until then, add existing users by ID.
    user_id: uuid.UUID
    role: MemberRole = MemberRole.VIEWER


class MemberUpdate(InputModel):
    role: MemberRole


class MemberOut(OutputModel):
    user_id: uuid.UUID
    role: MemberRole
    email: str | None
    full_name: str | None
    created_at: datetime
