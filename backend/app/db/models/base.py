from __future__ import annotations

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Declarative base. The schema itself is owned by supabase/migrations/*.sql;
    these models map onto it and are never used to create tables."""
