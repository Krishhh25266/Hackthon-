from __future__ import annotations

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    CompanyAccess,
    TenantSession,
    get_database,
    get_memory_provider,
    require_company_role,
)
from app.core.config import Settings, get_settings
from app.db.database import Database
from app.db.models import MemberRole, MemoryOperation
from app.integrations.memory.types import MemoryProvider
from app.schemas.common import ErrorResponse, Page, PageParams
from app.schemas.memory import (
    MemoryEventOut,
    MemoryStatusOut,
    NoteOut,
    NoteRequest,
    RecallOut,
    RecallRequest,
    ReflectOut,
    ReflectRequest,
)
from app.services.memory_service import MemoryService

router = APIRouter(prefix="/companies/{company_id}/memory", tags=["memory"])
_errors = {
    401: {"model": ErrorResponse},
    403: {"model": ErrorResponse},
    404: {"model": ErrorResponse},
}
_upstream = {
    **_errors,
    422: {"model": ErrorResponse},
    502: {"model": ErrorResponse},
    503: {"model": ErrorResponse},
}


def _service(
    db: Database = Depends(get_database),
    provider: MemoryProvider | None = Depends(get_memory_provider),
    settings: Settings = Depends(get_settings),
) -> MemoryService:
    return MemoryService(db, provider, settings)


@router.get("", response_model=MemoryStatusOut, responses=_errors, summary="Memory status")
async def memory_status(
    access: CompanyAccess = Depends(require_company_role(MemberRole.VIEWER)),
    session: AsyncSession = TenantSession,
    service: MemoryService = Depends(_service),
) -> MemoryStatusOut:
    return await service.status(session, access)


@router.post(
    "/recall",
    response_model=RecallOut,
    responses=_upstream,
    summary="Search this company's memory",
)
async def recall(
    body: RecallRequest,
    access: CompanyAccess = Depends(require_company_role(MemberRole.VIEWER)),
    service: MemoryService = Depends(_service),
) -> RecallOut:
    return await service.recall(access, body)


@router.post(
    "/reflect",
    response_model=ReflectOut,
    responses=_upstream,
    summary="Ask a question answered from this company's memory (analyst)",
)
async def reflect(
    body: ReflectRequest,
    access: CompanyAccess = Depends(require_company_role(MemberRole.ANALYST)),
    service: MemoryService = Depends(_service),
) -> ReflectOut:
    return await service.reflect(access, body)


@router.post(
    "/notes",
    response_model=NoteOut,
    status_code=status.HTTP_202_ACCEPTED,
    responses=_upstream,
    summary="Add a team note to this company's memory (analyst)",
)
async def add_note(
    body: NoteRequest,
    access: CompanyAccess = Depends(require_company_role(MemberRole.ANALYST)),
    service: MemoryService = Depends(_service),
) -> NoteOut:
    return await service.add_note(access, body)


@router.get(
    "/events",
    response_model=Page[MemoryEventOut],
    responses=_errors,
    summary="Audit log of memory operations",
)
async def memory_events(
    page: PageParams = Depends(),
    operation: MemoryOperation | None = Query(default=None),
    access: CompanyAccess = Depends(require_company_role(MemberRole.VIEWER)),
    session: AsyncSession = TenantSession,
) -> Page[MemoryEventOut]:
    return await MemoryService.list_events(
        session, access, operation=operation, limit=page.limit, offset=page.offset
    )
