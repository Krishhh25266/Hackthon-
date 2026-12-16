from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import delete, func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BusinessMetric


class MetricRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def create_many(
        self, company_id: uuid.UUID, rows: list[dict[str, Any]]
    ) -> list[BusinessMetric]:
        stmt = insert(BusinessMetric).returning(BusinessMetric)
        result = await self._s.scalars(stmt, [{**r, "company_id": company_id} for r in rows])
        return list(result.all())

    async def list(
        self, company_id: uuid.UUID, *, metric_name: str | None, limit: int, offset: int
    ) -> tuple[Sequence[BusinessMetric], int]:
        cond = [BusinessMetric.company_id == company_id]
        if metric_name:
            cond.append(BusinessMetric.metric_name == metric_name)
        total = await self._s.scalar(select(func.count()).select_from(BusinessMetric).where(*cond))
        items = (
            await self._s.scalars(
                select(BusinessMetric)
                .where(*cond)
                .order_by(
                    BusinessMetric.metric_name,
                    BusinessMetric.period_start.desc().nulls_last(),
                    BusinessMetric.created_at.desc(),
                )
                .limit(limit)
                .offset(offset)
            )
        ).all()
        return items, int(total or 0)

    async def delete(self, company_id: uuid.UUID, metric_id: uuid.UUID) -> bool:
        result = await self._s.execute(
            delete(BusinessMetric).where(
                BusinessMetric.id == metric_id, BusinessMetric.company_id == company_id
            )
        )
        return bool(result.rowcount)  # type: ignore[attr-defined]
