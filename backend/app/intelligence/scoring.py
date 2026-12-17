"""Deterministic scoring. The priority formula is also enforced by a database
trigger (migration 20261217100000); both must stay identical."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal

PRIORITY_WEIGHTS = {
    "expected_impact": Decimal("0.4"),
    "feasibility": Decimal("0.3"),
    "evidence_confidence": Decimal("0.2"),
    "strategic_fit": Decimal("0.1"),
}
SINGLE_SOURCE_FACTOR = 0.75


def clamp_score(value: float | int | None) -> float | None:
    if value is None:
        return None
    return float(min(max(value, 0), 100))


def priority(
    expected_impact: float | None,
    feasibility: float | None,
    evidence_confidence: float | None,
    strategic_fit: float | None,
) -> Decimal | None:
    """0.4 × impact + 0.3 × feasibility + 0.2 × evidence confidence + 0.1 × strategic fit.
    Any missing factor → None (no guessed priority)."""
    factors = (expected_impact, feasibility, evidence_confidence, strategic_fit)
    if any(f is None for f in factors):
        return None
    total = sum(
        (Decimal(str(f)) * w for f, w in zip(factors, PRIORITY_WEIGHTS.values(), strict=True)),
        Decimal(0),
    )
    return total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def evidence_confidence(confidences: Sequence[float], distinct_sources: int) -> float:
    """Computed from the evidence a recommendation actually cites, never by the model:
    100 × mean evidence confidence, × 0.75 when it all comes from a single source.
    No cited evidence → 0."""
    if not confidences or distinct_sources == 0:
        return 0.0
    mean = sum(confidences) / len(confidences)
    factor = SINGLE_SOURCE_FACTOR if distinct_sources == 1 else 1.0
    return round(min(max(mean, 0.0), 1.0) * 100 * factor, 2)


def normalized_score(number: float | None, unit: str | None) -> float | None:
    """Only units with an unambiguous 0–100 mapping are normalized; others stay None
    rather than being forced onto a scale."""
    if number is None or not unit:
        return None
    u = unit.strip().lower().replace(" ", "_")
    scale = {
        "rating_out_of_5": 20.0,
        "stars_out_of_5": 20.0,
        "rating_out_of_10": 10.0,
        "percent": 1.0,
        "%": 1.0,
    }.get(u)
    if scale is None:
        return None
    value = number * scale
    return round(value, 2) if 0 <= value <= 100 else None
