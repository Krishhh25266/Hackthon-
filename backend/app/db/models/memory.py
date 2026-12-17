from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Enum, ForeignKey, Text, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models.base import Base


class MemoryOperation(enum.StrEnum):
    PROVISION = "provision"
    RETAIN = "retain"
    RECALL = "recall"
    REFLECT = "reflect"


class MemoryEvent(Base):
    """Audit of memory operations: references and outcomes, never memory content."""

    __tablename__ = "memory_events"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    company_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("companies.id", ondelete="CASCADE")
    )
    operation: Mapped[MemoryOperation] = mapped_column(
        Enum(
            MemoryOperation,
            name="memory_operation",
            values_callable=lambda e: [m.value for m in e],
            create_type=False,
        )
    )
    status: Mapped[str] = mapped_column(Text)
    memory_category: Mapped[str | None] = mapped_column(Text)
    entity_type: Mapped[str | None] = mapped_column(Text)
    entity_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    latency_ms: Mapped[int | None]
    error_message: Mapped[str | None] = mapped_column(Text)
    metadata_: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
