from __future__ import annotations

from datetime import datetime
from typing import Any, ClassVar

from sqlalchemy import DateTime
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Declarative base. The schema itself is owned by supabase/migrations/*.sql;
    these models map onto it and are never used to create tables."""

    # Every timestamp column in the schema is `timestamptz`.
    type_annotation_map: ClassVar[dict[Any, Any]] = {datetime: DateTime(timezone=True)}
