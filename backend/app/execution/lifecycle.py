"""Status rules. The database enforces the same transitions
(private.recommendation_transition_allowed / private.action_transition_allowed);
the backend checks them first to return a clear error. Tests assert both agree."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from app.db.models import ActionStatus, RecommendationStatus

R = RecommendationStatus
A = ActionStatus

RECOMMENDATION_TRANSITIONS: dict[R, frozenset[R]] = {
    R.PROPOSED: frozenset({R.ACCEPTED, R.REJECTED}),
    R.ACCEPTED: frozenset({R.PLANNED, R.IN_PROGRESS, R.PAUSED, R.REJECTED}),
    R.PLANNED: frozenset({R.IN_PROGRESS, R.PAUSED, R.REJECTED}),
    R.IN_PROGRESS: frozenset({R.COMPLETED, R.PAUSED}),
    R.PAUSED: frozenset({R.PLANNED, R.IN_PROGRESS, R.REJECTED}),
    R.REJECTED: frozenset({R.PROPOSED}),  # reopen for reconsideration
    R.COMPLETED: frozenset(),
}

ACTION_TRANSITIONS: dict[A, frozenset[A]] = {
    A.PLANNED: frozenset({A.IN_PROGRESS, A.BLOCKED, A.CANCELLED}),
    A.IN_PROGRESS: frozenset({A.COMPLETED, A.BLOCKED, A.CANCELLED}),
    A.BLOCKED: frozenset({A.PLANNED, A.IN_PROGRESS, A.CANCELLED}),
    A.CANCELLED: frozenset({A.PLANNED}),
    A.COMPLETED: frozenset(),
}

OPEN_ACTION_STATUSES = frozenset({A.PLANNED, A.IN_PROGRESS, A.BLOCKED})
# Recommendations that can receive new actions, and those under which work may start.
ACCEPTS_ACTIONS = frozenset({R.ACCEPTED, R.PLANNED, R.IN_PROGRESS, R.PAUSED})
ALLOWS_WORK = frozenset({R.ACCEPTED, R.PLANNED, R.IN_PROGRESS})
# Closing a recommendation with open actions would leave orphaned work.
NEEDS_CLOSED_ACTIONS = frozenset({R.COMPLETED, R.REJECTED})


def recommendation_transition_allowed(src: R, dst: R) -> bool:
    return dst in RECOMMENDATION_TRANSITIONS[src]


def action_transition_allowed(src: A, dst: A) -> bool:
    return dst in ACTION_TRANSITIONS[src]


def change(baseline: Decimal | None, observed: Decimal) -> dict[str, Any]:
    """Arithmetic change from baseline. Deliberately says nothing about whether the
    change is good (that depends on the metric) or caused by any action."""
    if baseline is None:
        return {"absolute": None, "percent": None, "direction": None}
    diff = observed - baseline
    percent = None
    if baseline != 0:
        percent = (diff / abs(baseline) * 100).quantize(Decimal("0.01"))
    direction = "increase" if diff > 0 else "decrease" if diff < 0 else "no_change"
    return {"absolute": diff, "percent": percent, "direction": direction}
