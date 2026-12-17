"""Phase 7 units: lifecycle rules, outcome arithmetic and validation, memory records."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.db.models import ActionStatus, AttributionLevel, RecommendationStatus
from app.execution import lifecycle
from app.memory.banks import company_tag
from app.memory.records import KINDS, PROVENANCE, decision_item, outcome_item
from app.schemas.execution import ActionCreate, OutcomeCreate, RecommendationStatusUpdate

R, A = RecommendationStatus, ActionStatus
TODAY = datetime.now(UTC).date()


def test_every_status_has_rules_and_completed_is_final() -> None:
    assert set(lifecycle.RECOMMENDATION_TRANSITIONS) == set(R)
    assert set(lifecycle.ACTION_TRANSITIONS) == set(A)
    assert lifecycle.RECOMMENDATION_TRANSITIONS[R.COMPLETED] == frozenset()
    assert lifecycle.ACTION_TRANSITIONS[A.COMPLETED] == frozenset()
    assert not lifecycle.recommendation_transition_allowed(R.PROPOSED, R.COMPLETED)
    assert lifecycle.recommendation_transition_allowed(R.REJECTED, R.PROPOSED)
    for src, dsts in lifecycle.RECOMMENDATION_TRANSITIONS.items():
        assert src not in dsts


def test_change_is_arithmetic_only() -> None:
    assert lifecycle.change(None, Decimal(5)) == {
        "absolute": None,
        "percent": None,
        "direction": None,
    }
    assert lifecycle.change(Decimal(200), Decimal(250)) == {
        "absolute": Decimal(50),
        "percent": Decimal("25.00"),
        "direction": "increase",
    }
    assert lifecycle.change(Decimal(-40), Decimal(-20))["percent"] == Decimal("50.00")
    assert lifecycle.change(Decimal(0), Decimal(3)) == {
        "absolute": Decimal(3),
        "percent": None,
        "direction": "increase",
    }
    assert lifecycle.change(Decimal(7), Decimal(7))["direction"] == "no_change"


def _outcome(**kw) -> OutcomeCreate:  # noqa: ANN003
    base = dict(
        metric_name="Conversion rate",
        unit="percent",
        observed_value="3.4",
        period_start=TODAY - timedelta(days=30),
        period_end=TODAY,
        source="GA4 export",
    )
    return OutcomeCreate(**{**base, **kw})


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"period_end": TODAY + timedelta(days=5)}, "future"),
        ({"period_start": TODAY, "period_end": TODAY - timedelta(days=1)}, "before period_start"),
        ({"baseline_value": "2.9"}, "needs baseline_period"),
        (
            {
                "baseline_value": "2.9",
                "baseline_period_start": TODAY - timedelta(days=40),
                "baseline_period_end": TODAY - timedelta(days=10),
            },
            "must end before",
        ),
        ({"attribution": "correlation"}, "needs notes"),
        ({"attribution": "demonstrated_causation", "notes": "we think so"}, "needs notes"),
        ({"observed_value": "NaN"}, "finite"),
        ({"evil": 1}, "Extra inputs"),
    ],
)
def test_outcome_validation(overrides: dict, message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        _outcome(**overrides)


def test_valid_outcome_and_action_inputs() -> None:
    o = _outcome(
        baseline_value="2.9",
        baseline_period_start=TODAY - timedelta(days=60),
        baseline_period_end=TODAY - timedelta(days=31),
        attribution="correlation",
        notes="Rose in the month after launch; no control group was used.",
    )
    assert o.attribution == AttributionLevel.CORRELATION
    with pytest.raises(ValidationError, match="target_completion_date"):
        ActionCreate(title="x", start_date=TODAY, target_completion_date=TODAY - timedelta(1))
    with pytest.raises(ValidationError, match="rejection"):
        RecommendationStatusUpdate(status="rejected")
    assert RecommendationStatusUpdate(status="rejected", note="Too costly").note == "Too costly"


def test_memory_records_are_labelled_and_scoped() -> None:
    cid = uuid.uuid4()
    assert {"recommendation_decision", "action_update", "outcome"} <= set(KINDS)
    assert all(
        PROVENANCE[k] == "user_provided"
        for k in ("recommendation_decision", "action_update", "outcome")
    )
    rec = SimpleNamespace(id=uuid.uuid4(), title="Launch loyalty")
    item = decision_item(cid, rec, "proposed", "rejected", "Too costly this year")
    assert company_tag(cid) in item.tags and "kind:recommendation_decision" in item.tags
    assert item.metadata["company_id"] == str(cid) and "Too costly" in item.content

    out = SimpleNamespace(
        id=uuid.uuid4(),
        recommendation_id=rec.id,
        action_id=None,
        metric_name="Repeat rate",
        unit="percent",
        baseline_value=None,
        baseline_period_start=None,
        baseline_period_end=None,
        observed_value=Decimal("31.5"),
        period_start=date(2026, 11, 1),
        period_end=date(2026, 11, 30),
        source="CRM",
        attribution=AttributionLevel.UNKNOWN,
        notes=None,
    )
    text = outcome_item(cid, out, rec.title, None).content
    assert "not shown to be caused" in text and "no baseline recorded" in text
    assert "31.5 percent" in text
