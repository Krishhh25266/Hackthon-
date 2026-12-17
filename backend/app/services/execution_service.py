"""Execution tracking: recommendation lifecycle, business actions and outcomes.

Runs in the caller's tenant session, so RLS applies on top of the role checks here.
Status rules are checked here for clear errors and again by database triggers. Memory
items describing what the team decided, did and measured are collected in
``pending_memory`` and retained by the route after the transaction commits.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import delete, func, insert, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CompanyAccess, authorize_company
from app.core.exceptions import ConflictError, NotFoundError, UnprocessableError
from app.core.security import CurrentUser
from app.db.models import (
    ActionStatus,
    AttributionLevel,
    BusinessAction,
    CompanyMember,
    MemberRole,
    Outcome,
    Recommendation,
    RecommendationEvent,
    RecommendationStatus,
)
from app.execution import lifecycle
from app.integrations.memory.types import MemoryItem
from app.memory.records import (
    KIND_ACTION,
    KIND_DECISION,
    KIND_OUTCOME,
    action_item,
    decision_item,
    outcome_item,
)
from app.schemas.common import Page
from app.schemas.execution import (
    ActionCreate,
    ActionOut,
    ActionUpdate,
    ExecutionSummaryOut,
    OutcomeCreate,
    OutcomeOut,
    OutcomeUpdate,
    OverdueAction,
    RecommendationEventOut,
    RecommendationStatusUpdate,
    check_attribution,
)
from app.schemas.intelligence import RecommendationOut

R = RecommendationStatus
A = ActionStatus
_SET_STATUS_CONTEXT = text(
    "select set_config('businessedge.status_note', :note, true), "
    "set_config('businessedge.status_actor', :actor, true)"
)


@dataclass(frozen=True, slots=True)
class PendingMemory:
    company_id: uuid.UUID
    item: MemoryItem
    category: str
    entity_type: str
    entity_id: uuid.UUID


def _today() -> date:
    return datetime.now(UTC).date()


def action_out(action: BusinessAction) -> ActionOut:
    out = ActionOut.model_validate(action)
    out.overdue = bool(
        action.status in lifecycle.OPEN_ACTION_STATUSES
        and action.target_completion_date
        and action.target_completion_date < _today()
    )
    return out


def outcome_out(outcome: Outcome) -> OutcomeOut:
    data = {c: getattr(outcome, c) for c in OutcomeOut.model_fields if hasattr(outcome, c)}
    data["change"] = lifecycle.change(outcome.baseline_value, outcome.observed_value)
    return OutcomeOut.model_validate(data)


class ExecutionService:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session
        self.pending_memory: list[PendingMemory] = []

    # --- Access ---------------------------------------------------------------------------

    async def _authorize(
        self, user: CurrentUser, company_id: uuid.UUID | None, role: MemberRole, what: str
    ) -> CompanyAccess:
        # Rows are visible only to members (RLS), so foreign IDs read as missing.
        if company_id is None:
            raise NotFoundError(f"{what} not found.")
        try:
            return await authorize_company(self._s, user, company_id, role)
        except NotFoundError:
            raise NotFoundError(f"{what} not found.") from None

    async def _recommendation(
        self, user: CurrentUser, rec_id: uuid.UUID, role: MemberRole, *, lock: bool = False
    ) -> tuple[Recommendation, CompanyAccess]:
        company_id = await self._s.scalar(
            select(Recommendation.company_id).where(Recommendation.id == rec_id)
        )
        access = await self._authorize(user, company_id, role, "Recommendation")
        query = select(Recommendation).where(
            Recommendation.id == rec_id, Recommendation.company_id == access.company_id
        )
        rec = await self._s.scalar(query.with_for_update() if lock else query)
        if rec is None:
            raise NotFoundError("Recommendation not found.")
        return rec, access

    async def _action(
        self, user: CurrentUser, action_id: uuid.UUID, role: MemberRole
    ) -> tuple[BusinessAction, CompanyAccess]:
        company_id = await self._s.scalar(
            select(BusinessAction.company_id).where(BusinessAction.id == action_id)
        )
        access = await self._authorize(user, company_id, role, "Action")
        action = await self._s.scalar(
            select(BusinessAction).where(
                BusinessAction.id == action_id, BusinessAction.company_id == access.company_id
            )
        )
        if action is None:
            raise NotFoundError("Action not found.")
        return action, access

    async def _outcome(
        self, user: CurrentUser, outcome_id: uuid.UUID, role: MemberRole
    ) -> tuple[Outcome, CompanyAccess]:
        company_id = await self._s.scalar(
            select(Outcome.company_id).where(Outcome.id == outcome_id)
        )
        access = await self._authorize(user, company_id, role, "Outcome")
        outcome = await self._s.scalar(
            select(Outcome).where(Outcome.id == outcome_id, Outcome.company_id == access.company_id)
        )
        if outcome is None:
            raise NotFoundError("Outcome not found.")
        return outcome, access

    # --- Recommendation lifecycle -------------------------------------------------------

    async def _open_actions(self, rec: Recommendation) -> int:
        return (
            await self._s.scalar(
                select(func.count())
                .select_from(BusinessAction)
                .where(
                    BusinessAction.recommendation_id == rec.id,
                    BusinessAction.company_id == rec.company_id,
                    BusinessAction.status.in_(lifecycle.OPEN_ACTION_STATUSES),
                )
            )
            or 0
        )

    async def _set_status(
        self, rec: Recommendation, to: R, *, note: str | None, actor: str
    ) -> None:
        # The history row is written by a database trigger from these settings.
        await self._s.execute(_SET_STATUS_CONTEXT, {"note": note or "", "actor": actor})
        rec.status = to
        await self._s.flush()
        await self._s.refresh(rec)

    async def transition(
        self, user: CurrentUser, rec_id: uuid.UUID, body: RecommendationStatusUpdate
    ) -> RecommendationOut:
        rec, access = await self._recommendation(user, rec_id, MemberRole.ANALYST, lock=True)
        src, dst = rec.status, body.status
        if src == dst:
            return RecommendationOut.model_validate(rec)
        if not lifecycle.recommendation_transition_allowed(src, dst):
            allowed = sorted(s.value for s in lifecycle.RECOMMENDATION_TRANSITIONS[src])
            raise ConflictError(
                f"A {src.value} recommendation cannot become {dst.value}.",
                details={"allowed": allowed},
            )
        if dst in lifecycle.NEEDS_CLOSED_ACTIONS and (n := await self._open_actions(rec)):
            raise ConflictError(
                f"{n} action(s) are still open; complete or cancel them first.",
                details={"open_actions": n},
            )
        await self._set_status(rec, dst, note=body.note, actor="user")
        self.pending_memory.append(
            PendingMemory(
                access.company_id,
                decision_item(access.company_id, rec, src.value, dst.value, body.note),
                KIND_DECISION,
                "recommendation",
                rec.id,
            )
        )
        return RecommendationOut.model_validate(rec)

    async def history(self, user: CurrentUser, rec_id: uuid.UUID) -> list[RecommendationEventOut]:
        rec, _ = await self._recommendation(user, rec_id, MemberRole.VIEWER)
        rows = (
            await self._s.scalars(
                select(RecommendationEvent)
                .where(
                    RecommendationEvent.recommendation_id == rec.id,
                    RecommendationEvent.company_id == rec.company_id,
                )
                .order_by(RecommendationEvent.created_at, RecommendationEvent.id)
            )
        ).all()
        return [RecommendationEventOut.model_validate(r) for r in rows]

    # --- Actions -----------------------------------------------------------------------------

    async def _check_owner(self, company_id: uuid.UUID, owner: uuid.UUID | None) -> None:
        if owner is None:
            return
        member = await self._s.scalar(
            select(CompanyMember.user_id).where(
                CompanyMember.company_id == company_id, CompanyMember.user_id == owner
            )
        )
        if member is None:
            raise UnprocessableError("owner_user_id must be a member of the company.")

    async def create_action(
        self, user: CurrentUser, rec_id: uuid.UUID, body: ActionCreate
    ) -> ActionOut:
        rec, access = await self._recommendation(user, rec_id, MemberRole.ANALYST, lock=True)
        if rec.status not in lifecycle.ACCEPTS_ACTIONS:
            raise ConflictError(
                f"Actions can only be added to accepted, planned, in-progress or paused "
                f"recommendations; this one is {rec.status.value}."
            )
        await self._check_owner(access.company_id, body.owner_user_id)
        values = body.model_dump(exclude_none=True)
        action = await self._s.scalar(
            insert(BusinessAction)
            .values(company_id=access.company_id, recommendation_id=rec.id, **values)
            .returning(BusinessAction)
        )
        if rec.status == R.ACCEPTED:
            await self._set_status(
                rec, R.PLANNED, note=f"First action planned: {action.title}", actor="system"
            )
        return action_out(action)

    async def list_actions(
        self,
        access: CompanyAccess,
        *,
        status: ActionStatus | None,
        recommendation_id: uuid.UUID | None,
        overdue: bool | None,
        limit: int,
        offset: int,
    ) -> Page[ActionOut]:
        where: list[Any] = [BusinessAction.company_id == access.company_id]
        if status is not None:
            where.append(BusinessAction.status == status)
        if recommendation_id is not None:
            where.append(BusinessAction.recommendation_id == recommendation_id)
        late = (BusinessAction.status.in_(lifecycle.OPEN_ACTION_STATUSES)) & (
            BusinessAction.target_completion_date < _today()
        )
        if overdue is True:
            where.append(late)
        elif overdue is False:
            where.append(~late | BusinessAction.target_completion_date.is_(None))
        total = await self._s.scalar(select(func.count()).select_from(BusinessAction).where(*where))
        rows = (
            await self._s.scalars(
                select(BusinessAction)
                .where(*where)
                .order_by(
                    BusinessAction.target_completion_date.asc().nulls_last(),
                    BusinessAction.created_at,
                    BusinessAction.id,
                )
                .limit(limit)
                .offset(offset)
            )
        ).all()
        return Page(
            items=[action_out(a) for a in rows], total=total or 0, limit=limit, offset=offset
        )

    async def get_action(self, user: CurrentUser, action_id: uuid.UUID) -> ActionOut:
        action, _ = await self._action(user, action_id, MemberRole.VIEWER)
        return action_out(action)

    async def update_action(
        self, user: CurrentUser, action_id: uuid.UUID, body: ActionUpdate
    ) -> ActionOut:
        action, access = await self._action(user, action_id, MemberRole.ANALYST)
        changes = body.model_dump(exclude_unset=True)
        if not changes:
            return action_out(action)
        rec = await self._s.scalar(
            select(Recommendation)
            .where(
                Recommendation.id == action.recommendation_id,
                Recommendation.company_id == access.company_id,
            )
            .with_for_update()
        )
        assert rec is not None  # noqa: S101  (composite FK)
        src = action.status
        dst = changes.get("status", src)
        if dst != src:
            if not lifecycle.action_transition_allowed(src, dst):
                allowed = sorted(s.value for s in lifecycle.ACTION_TRANSITIONS[src])
                raise ConflictError(
                    f"A {src.value} action cannot become {dst.value}.",
                    details={"allowed": allowed},
                )
            if dst in (A.IN_PROGRESS, A.PLANNED) and rec.status not in lifecycle.ALLOWS_WORK:
                raise ConflictError(
                    f"The recommendation is {rec.status.value}; resume it before "
                    "starting or re-planning its actions."
                )
        if "owner_user_id" in changes:
            await self._check_owner(access.company_id, changes["owner_user_id"])

        merged = {
            "start_date": action.start_date,
            "target_completion_date": action.target_completion_date,
            "actual_completion_date": action.actual_completion_date,
            **{k: v for k, v in changes.items() if k.endswith("_date")},
        }
        if dst == A.IN_PROGRESS and src != A.IN_PROGRESS and merged["start_date"] is None:
            merged["start_date"] = changes["start_date"] = _today()
        if dst == A.COMPLETED:
            if merged["actual_completion_date"] is None:
                merged["actual_completion_date"] = changes["actual_completion_date"] = _today()
        elif merged["actual_completion_date"] is not None:
            raise UnprocessableError("actual_completion_date is only set on completed actions.")
        start = merged["start_date"]
        for field in ("target_completion_date", "actual_completion_date"):
            if start and merged[field] and merged[field] < start:
                raise UnprocessableError(f"{field} cannot be before start_date.")
        if dst == A.COMPLETED and merged["actual_completion_date"] > _today():
            raise UnprocessableError("actual_completion_date cannot be in the future.")

        for key, value in changes.items():
            setattr(action, key, value)
        await self._s.flush()
        await self._s.refresh(action)

        if dst != src:
            if dst == A.IN_PROGRESS and rec.status in (R.ACCEPTED, R.PLANNED):
                await self._set_status(
                    rec, R.IN_PROGRESS, note=f"Work started: {action.title}", actor="system"
                )
            if dst in (A.COMPLETED, A.CANCELLED, A.BLOCKED):
                self.pending_memory.append(
                    PendingMemory(
                        access.company_id,
                        action_item(access.company_id, action, rec.title),
                        KIND_ACTION,
                        "business_action",
                        action.id,
                    )
                )
        return action_out(action)

    async def delete_action(self, user: CurrentUser, action_id: uuid.UUID) -> None:
        action, access = await self._action(user, action_id, MemberRole.ADMIN)
        result = await self._s.execute(
            delete(BusinessAction).where(
                BusinessAction.id == action.id, BusinessAction.company_id == access.company_id
            )
        )
        if not result.rowcount:
            raise NotFoundError("Action not found.")

    # --- Outcomes ------------------------------------------------------------------------

    async def create_outcome(self, access: CompanyAccess, body: OutcomeCreate) -> OutcomeOut:
        values = body.model_dump(exclude_none=True)
        action = rec = None
        if body.action_id is not None:
            action = await self._s.scalar(
                select(BusinessAction).where(
                    BusinessAction.id == body.action_id,
                    BusinessAction.company_id == access.company_id,
                )
            )
            if action is None:
                raise UnprocessableError("action_id does not refer to an action of this company.")
            if body.recommendation_id not in (None, action.recommendation_id):
                raise UnprocessableError("The action belongs to a different recommendation.")
            values["recommendation_id"] = action.recommendation_id
            if action.start_date and body.period_end < action.start_date:
                raise UnprocessableError(
                    "The measured period ends before the action started; record it as a "
                    "baseline instead."
                )
        rec_id = values.get("recommendation_id")
        if rec_id is not None:
            rec = await self._s.scalar(
                select(Recommendation).where(
                    Recommendation.id == rec_id, Recommendation.company_id == access.company_id
                )
            )
            if rec is None:
                raise UnprocessableError(
                    "recommendation_id does not refer to a recommendation of this company."
                )
        outcome = await self._s.scalar(
            insert(Outcome).values(company_id=access.company_id, **values).returning(Outcome)
        )
        self.pending_memory.append(
            PendingMemory(
                access.company_id,
                outcome_item(
                    access.company_id,
                    outcome,
                    rec.title if rec else None,
                    action.title if action else None,
                ),
                KIND_OUTCOME,
                "outcome",
                outcome.id,
            )
        )
        return outcome_out(outcome)

    async def list_outcomes(
        self,
        access: CompanyAccess,
        *,
        recommendation_id: uuid.UUID | None,
        action_id: uuid.UUID | None,
        limit: int,
        offset: int,
    ) -> Page[OutcomeOut]:
        where: list[Any] = [Outcome.company_id == access.company_id]
        if recommendation_id is not None:
            where.append(Outcome.recommendation_id == recommendation_id)
        if action_id is not None:
            where.append(Outcome.action_id == action_id)
        total = await self._s.scalar(select(func.count()).select_from(Outcome).where(*where))
        rows = (
            await self._s.scalars(
                select(Outcome)
                .where(*where)
                .order_by(Outcome.period_end.desc(), Outcome.created_at.desc(), Outcome.id)
                .limit(limit)
                .offset(offset)
            )
        ).all()
        return Page(
            items=[outcome_out(o) for o in rows], total=total or 0, limit=limit, offset=offset
        )

    async def get_outcome(self, user: CurrentUser, outcome_id: uuid.UUID) -> OutcomeOut:
        outcome, _ = await self._outcome(user, outcome_id, MemberRole.VIEWER)
        return outcome_out(outcome)

    async def update_outcome(
        self, user: CurrentUser, outcome_id: uuid.UUID, body: OutcomeUpdate
    ) -> OutcomeOut:
        outcome, _ = await self._outcome(user, outcome_id, MemberRole.ANALYST)
        changes = body.model_dump(exclude_unset=True)
        if not changes:
            return outcome_out(outcome)
        attribution = changes.get("attribution", outcome.attribution)
        notes = changes.get("notes", outcome.notes)
        try:
            check_attribution(AttributionLevel(attribution), notes)
        except ValueError as exc:
            raise UnprocessableError(str(exc)) from None
        for key, value in changes.items():
            setattr(outcome, key, value)
        await self._s.flush()
        await self._s.refresh(outcome)
        return outcome_out(outcome)

    async def delete_outcome(self, user: CurrentUser, outcome_id: uuid.UUID) -> None:
        outcome, access = await self._outcome(user, outcome_id, MemberRole.ADMIN)
        await self._s.execute(
            delete(Outcome).where(Outcome.id == outcome.id, Outcome.company_id == access.company_id)
        )

    # --- Summary -------------------------------------------------------------------------

    async def summary(self, access: CompanyAccess) -> ExecutionSummaryOut:
        cid = access.company_id

        async def counts(column: Any, model: Any) -> dict[str, int]:
            rows = await self._s.execute(
                select(column, func.count()).where(model.company_id == cid).group_by(column)
            )
            return {str(getattr(k, "value", k)): n for k, n in rows.all()}

        overdue = (
            await self._s.scalars(
                select(BusinessAction)
                .where(
                    BusinessAction.company_id == cid,
                    BusinessAction.status.in_(lifecycle.OPEN_ACTION_STATUSES),
                    BusinessAction.target_completion_date < _today(),
                )
                .order_by(BusinessAction.target_completion_date, BusinessAction.id)
                .limit(20)
            )
        ).all()
        measured = select(Outcome.recommendation_id).where(
            Outcome.company_id == cid, Outcome.recommendation_id.is_not(None)
        )
        unmeasured = await self._s.scalar(
            select(func.count())
            .select_from(Recommendation)
            .where(
                Recommendation.company_id == cid,
                Recommendation.status == R.COMPLETED,
                Recommendation.id.not_in(measured),
            )
        )
        by_attribution = await counts(Outcome.attribution, Outcome)
        return ExecutionSummaryOut(
            recommendations_by_status=await counts(Recommendation.status, Recommendation),
            actions_by_status=await counts(BusinessAction.status, BusinessAction),
            overdue_actions=[OverdueAction.model_validate(a) for a in overdue],
            outcomes_total=sum(by_attribution.values()),
            outcomes_by_attribution=by_attribution,
            completed_without_outcome=unmeasured or 0,
        )
