"""Business performance metrics supplied by the company."""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CompanyAccess
from app.core.exceptions import NotFoundError
from app.db.repositories.metric_repository import MetricRepository
from app.schemas.common import Page
from app.schemas.metric import MetricBatchCreate, MetricOut


class MetricService:
    def __init__(self, session: AsyncSession) -> None:
        self._repo = MetricRepository(session)

    async def create_many(self, access: CompanyAccess, data: MetricBatchCreate) -> list[MetricOut]:
        rows = []
        for m in data.metrics:
            values = m.model_dump(exclude={"metadata"})
            values["metadata_"] = m.metadata
            rows.append(values)
        created = await self._repo.create_many(access.company_id, rows)
        return [MetricOut.model_validate(r) for r in created]

    async def list(
        self, access: CompanyAccess, *, metric_name: str | None, limit: int, offset: int
    ) -> Page[MetricOut]:
        items, total = await self._repo.list(
            access.company_id, metric_name=metric_name, limit=limit, offset=offset
        )
        return Page(
            items=[MetricOut.model_validate(m) for m in items],
            total=total,
            limit=limit,
            offset=offset,
        )

    async def delete(self, access: CompanyAccess, metric_id: uuid.UUID) -> None:
        if not await self._repo.delete(access.company_id, metric_id):
            raise NotFoundError("Metric not found.")
