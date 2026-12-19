"""What gets written to a company's memory, and how it is labelled.

Labels keep the difference between kinds of knowledge visible after recall:
  * company_profile / user_note — supplied by the company's users
  * research_evidence — unverified excerpts from web sources, with their URL
  * research_run_summary — the system's own record of what research ran
  * analysis_summary / recommendation — the AI's interpretation, never fact
  * recommendation_decision / action_update / outcome — what the team decided, did and
    measured (user-provided; outcomes keep their attribution level)
Nothing here adds facts that are not in the source rows.

Every item in one retain batch has its own document_id: Hindsight processes asynchronous
batch items in parallel and rejects (HTTP 400) a batch with duplicate document_ids. Items of
one research run or analysis share a document_id prefix, and their run/analysis ID is kept
in metadata.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from typing import Any

from app.integrations.memory.types import MemoryItem
from app.memory.banks import company_tag, kind_tag

MAX_ITEM_CHARS = 2_000

KIND_COMPANY_PROFILE = "company_profile"
KIND_RESEARCH_EVIDENCE = "research_evidence"
KIND_RESEARCH_RUN = "research_run_summary"
KIND_USER_NOTE = "user_note"
KIND_ANALYSIS_SUMMARY = "analysis_summary"
KIND_RECOMMENDATION = "recommendation"
KIND_DECISION = "recommendation_decision"
KIND_ACTION = "action_update"
KIND_OUTCOME = "outcome"
KINDS = (
    KIND_COMPANY_PROFILE,
    KIND_RESEARCH_EVIDENCE,
    KIND_RESEARCH_RUN,
    KIND_USER_NOTE,
    KIND_ANALYSIS_SUMMARY,
    KIND_RECOMMENDATION,
    KIND_DECISION,
    KIND_ACTION,
    KIND_OUTCOME,
)

# How each kind should be read once recalled.
PROVENANCE = {
    KIND_COMPANY_PROFILE: "user_provided",
    KIND_USER_NOTE: "user_provided",
    KIND_RESEARCH_EVIDENCE: "unverified_research",
    KIND_RESEARCH_RUN: "system_record",
    KIND_ANALYSIS_SUMMARY: "ai_interpretation",
    KIND_RECOMMENDATION: "ai_interpretation",
    KIND_DECISION: "user_provided",
    KIND_ACTION: "user_provided",
    KIND_OUTCOME: "user_provided",
}


def provenance_for(kind: str | None, fact_type: str | None) -> str:
    if fact_type == "observation":
        return "memory_synthesis"  # consolidated by the memory service, not a source
    return PROVENANCE.get(kind or "", "unknown")


def _clip(text: str, limit: int = MAX_ITEM_CHARS) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _base(company_id: uuid.UUID, kind: str, extra_tags: Sequence[str] = ()) -> dict[str, Any]:
    return {
        "tags": [company_tag(company_id), kind_tag(kind), *extra_tags],
        "metadata": {"company_id": str(company_id), "kind": kind},
    }


def _join(values: Any) -> str | None:
    if not values:
        return None
    if isinstance(values, list):
        parts = [v if isinstance(v, str) else str(v.get("name") or v) for v in values]
        return ", ".join(p for p in parts if p) or None
    return str(values)


def company_profile_items(company: Any, competitors: Sequence[Any]) -> list[MemoryItem]:
    """The profile as the company's users entered it. Empty fields are left out,
    never filled with guesses."""
    fields = [
        ("Industry", company.industry),
        ("Country", company.country),
        ("Operating regions", _join(company.operating_regions)),
        ("Website", company.website),
        ("Description", company.description),
        ("Business model", company.business_model),
        ("Value proposition", company.value_proposition),
        ("Target customers", _join(company.target_customers)),
        ("Products and services", _join(company.products_services)),
        ("Strategic goals", _join(company.strategic_goals)),
    ]
    lines = [f"{k}: {v}" for k, v in fields if v]
    base = _base(company.id, KIND_COMPANY_PROFILE)
    items = [
        MemoryItem(
            content=_clip(
                f"Company profile of {company.name} (as entered by its team). " + "; ".join(lines)
            ),
            context="Company profile supplied by the company's users.",
            document_id="company-profile",
            update_mode="replace",
            **base,
        )
    ]
    if competitors:
        roster = "; ".join(
            f"{c.name} ({c.relationship_type.value.replace('_', ' ')})"
            + (f", website {c.website}" if c.website else "")
            for c in competitors
        )
        items.append(
            MemoryItem(
                content=_clip(f"Competitors tracked by {company.name}: {roster}."),
                context="Competitor list supplied by the company's users.",
                document_id="competitor-roster",
                update_mode="replace",
                **_base(company.id, KIND_COMPANY_PROFILE),
            )
        )
    return items


@dataclass(frozen=True, slots=True)
class EvidenceRecord:
    id: uuid.UUID
    claim: str
    category: str | None
    source_url: str | None
    source_title: str | None
    source_type: str | None
    confidence: float | None
    publication_date: date | None
    collected_at: datetime
    competitor_id: uuid.UUID | None
    subject_name: str


def user_tag(user_id: uuid.UUID) -> str:
    """Who added or requested a memory. Attribution only: access is decided by company
    membership, never by this tag."""
    return f"user:{user_id}"


def research_items(
    company_id: uuid.UUID,
    run_id: uuid.UUID,
    evidence: Sequence[EvidenceRecord],
    stats: dict[str, Any],
    requested_by: uuid.UUID | None = None,
) -> list[MemoryItem]:
    doc = f"research-run-{run_id}"
    author = [user_tag(requested_by)] if requested_by else []
    items: list[MemoryItem] = []
    for e in evidence:
        subject = f"competitor:{e.competitor_id}" if e.competitor_id else "subject:own_company"
        source = e.source_title or e.source_url or "unknown source"
        published = (
            datetime.combine(e.publication_date, time(), tzinfo=UTC) if e.publication_date else None
        )
        base = _base(
            company_id, KIND_RESEARCH_EVIDENCE, [subject, f"category:{e.category}", *author]
        )
        base["metadata"].update(
            {
                "evidence_id": str(e.id),
                "research_run_id": str(run_id),
                "category": e.category or "",
                "subject": e.subject_name,
                "source_url": e.source_url or "",
                "source_type": e.source_type or "",
                "confidence": "" if e.confidence is None else f"{e.confidence:.3f}",
                "verification": "unverified",
            }
        )
        items.append(
            MemoryItem(
                content=_clip(
                    f"Unverified web research excerpt about {e.subject_name} "
                    f"({e.category}), from {source}"
                    + (f" <{e.source_url}>" if e.source_url else "")
                    + f": {e.claim}"
                ),
                context="Excerpt from a public web source. A claim by that source, "
                "not a verified fact.",
                timestamp=published or e.collected_at,
                document_id=f"{doc}-evidence-{e.id}",
                **base,
            )
        )
    by_cat = stats.get("evidence_by_category") or {}
    summary = (
        f"Research run {run_id} saved {stats.get('evidence_saved', 0)} evidence items"
        + (" (" + ", ".join(f"{k}: {v}" for k, v in sorted(by_cat.items())) + ")" if by_cat else "")
        + f"; {stats.get('searches_failed', 0)} searches and "
        f"{stats.get('extractions_failed', 0)} website extractions failed; "
        f"{stats.get('searches_empty', 0)} searches found nothing."
    )
    base = _base(company_id, KIND_RESEARCH_RUN, author)
    base["metadata"]["research_run_id"] = str(run_id)
    if requested_by:
        base["metadata"]["requested_by"] = str(requested_by)
    items.append(
        MemoryItem(
            content=summary,
            context="System record of a research run.",
            timestamp=datetime.now(UTC),
            document_id=f"{doc}-summary",
            **base,
        )
    )
    return items


def note_item(
    company_id: uuid.UUID, user_id: uuid.UUID, text: str, topic: str | None
) -> MemoryItem:
    base = _base(
        company_id, KIND_USER_NOTE, [user_tag(user_id), *([f"topic:{topic}"] if topic else [])]
    )
    base["metadata"].update({"author_id": str(user_id), **({"topic": topic} if topic else {})})
    return MemoryItem(
        content=_clip(text, 4_000),
        context="Note added by a member of the company's team (user-provided, not "
        "independently verified).",
        timestamp=datetime.now(UTC),
        **base,
    )


def analysis_items(
    company_id: uuid.UUID,
    analysis_id: uuid.UUID,
    summary: str,
    gaps: Sequence[dict[str, Any]],
    recommendations: Sequence[dict[str, Any]],
) -> list[MemoryItem]:
    doc = f"analysis-{analysis_id}"
    now = datetime.now(UTC)
    gap_text = "; ".join(f"{g['title']} ({g['severity']}, {g['statement_type']})" for g in gaps)
    base = _base(company_id, KIND_ANALYSIS_SUMMARY)
    base["metadata"]["gap_analysis_id"] = str(analysis_id)
    items = [
        MemoryItem(
            content=_clip(f"AI gap analysis {analysis_id}: {summary} Gaps: {gap_text or 'none'}."),
            context="AI interpretation of research evidence; not a verified fact.",
            timestamp=now,
            document_id=f"{doc}-summary",
            **base,
        )
    ]
    for r in recommendations:
        base = _base(company_id, KIND_RECOMMENDATION)
        base["metadata"].update(
            {
                "recommendation_id": str(r["id"]),
                "gap_analysis_id": str(analysis_id),
                "status": str(r.get("status", "proposed")),
            }
        )
        prio = r.get("priority_score")
        items.append(
            MemoryItem(
                content=_clip(
                    f"AI recommendation ({r.get('status', 'proposed')}): {r['title']}. "
                    f"{r['description']} Priority {prio if prio is not None else 'unscored'} "
                    f"(impact {r['expected_impact']}, feasibility {r['feasibility']}, "
                    f"evidence confidence {r['evidence_confidence']}, "
                    f"strategic fit {r['strategic_fit']})."
                ),
                context="AI-generated recommendation; a proposal, not an outcome.",
                timestamp=now,
                document_id=f"{doc}-recommendation-{r['id']}",
                **base,
            )
        )
    return items


# --- Execution feedback (Phase 7) -----------------------------------------------------------

_ATTRIBUTION_TEXT = {
    "unknown": "attribution unknown: not shown to be caused by the work",
    "correlation": "correlated with the work; causation not established",
    "demonstrated_causation": "the team reports a demonstrated causal link",
}


def decision_item(
    company_id: uuid.UUID,
    recommendation: Any,
    from_status: str,
    to_status: str,
    note: str | None,
) -> MemoryItem:
    base = _base(company_id, KIND_DECISION, [f"recommendation:{recommendation.id}"])
    base["metadata"].update(
        {
            "recommendation_id": str(recommendation.id),
            "from_status": from_status,
            "to_status": to_status,
        }
    )
    return MemoryItem(
        content=_clip(
            f'The team moved recommendation "{recommendation.title}" from {from_status} '
            f"to {to_status}." + (f" Reason given: {note}" if note else " No reason given.")
        ),
        context="Decision recorded by the company's team (user-provided).",
        timestamp=datetime.now(UTC),
        document_id=f"recommendation-{recommendation.id}",
        **base,
    )


def action_item(company_id: uuid.UUID, action: Any, recommendation_title: str) -> MemoryItem:
    base = _base(company_id, KIND_ACTION, [f"recommendation:{action.recommendation_id}"])
    base["metadata"].update(
        {
            "action_id": str(action.id),
            "recommendation_id": str(action.recommendation_id),
            "status": str(action.status),
        }
    )
    parts = [
        f'Action "{action.title}" for recommendation "{recommendation_title}" is now '
        f"{action.status}."
    ]
    if action.start_date:
        parts.append(f"Started {action.start_date}.")
    if action.actual_completion_date:
        parts.append(f"Completed {action.actual_completion_date}.")
    if action.expected_outcome:
        parts.append(f"Expected outcome: {action.expected_outcome}")
    if action.actual_outcome:
        parts.append(f"Reported outcome: {action.actual_outcome}")
    return MemoryItem(
        content=_clip(" ".join(parts)),
        context="Execution update recorded by the company's team (user-provided).",
        timestamp=datetime.now(UTC),
        document_id=f"action-{action.id}",
        **base,
    )


def outcome_item(
    company_id: uuid.UUID,
    outcome: Any,
    recommendation_title: str | None,
    action_title: str | None,
) -> MemoryItem:
    extra = [f"recommendation:{outcome.recommendation_id}"] if outcome.recommendation_id else []
    base = _base(company_id, KIND_OUTCOME, extra)
    base["metadata"].update(
        {
            "outcome_id": str(outcome.id),
            "recommendation_id": str(outcome.recommendation_id or ""),
            "action_id": str(outcome.action_id or ""),
            "attribution": str(outcome.attribution),
        }
    )
    unit = f" {outcome.unit}" if outcome.unit else ""
    about = (f' after action "{action_title}"' if action_title else "") + (
        f' for recommendation "{recommendation_title}"' if recommendation_title else ""
    )
    baseline = (
        f"baseline {outcome.baseline_value}{unit} ({outcome.baseline_period_start} to "
        f"{outcome.baseline_period_end}), "
        if outcome.baseline_value is not None
        else "no baseline recorded, "
    )
    attribution = _ATTRIBUTION_TEXT.get(str(outcome.attribution), "attribution unknown")
    text = (
        f"Measured outcome{about}: {outcome.metric_name} was {outcome.observed_value}{unit} "
        f"from {outcome.period_start} to {outcome.period_end}; {baseline}source: "
        f"{outcome.source}; {attribution}." + (f" Notes: {outcome.notes}" if outcome.notes else "")
    )
    return MemoryItem(
        content=_clip(text),
        context="Measurement reported by the company's team (user-provided).",
        timestamp=datetime.now(UTC),
        document_id=f"outcome-{outcome.id}",
        **base,
    )
