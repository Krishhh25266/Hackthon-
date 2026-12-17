"""Grounding: what the model is shown, and what of its output is accepted.

The model sees evidence under short aliases (E1, E2…) and subjects as SELF / C1, C2…
Everything it returns is mapped back and checked:
  * citations must be aliases it was shown; unknown ones are dropped
  * an extracted value must quote, verbatim, an excerpt it cites about the same
    subject, and any number must appear in that quote; otherwise it is rejected
  * a gap or opportunity without valid evidence is downgraded to a hypothesis
  * impact / feasibility / fit are clamped to 0–100; evidence confidence is
    computed here from the cited evidence, not taken from the model
"""

from __future__ import annotations

import re
import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from app.intelligence import llm_schemas as s
from app.intelligence.scoring import clamp_score, evidence_confidence, normalized_score
from app.research.url_safety import hostname

EXCERPT_CHARS = 600
SELF = "SELF"


@dataclass(frozen=True, slots=True)
class Subject:
    alias: str
    name: str
    competitor_id: uuid.UUID | None
    relationship: str | None


@dataclass(frozen=True, slots=True)
class EvidenceRef:
    alias: str
    id: uuid.UUID
    subject: str  # subject alias
    category: str
    excerpt: str
    source_url: str | None
    source_type: str | None
    confidence: float
    publication_date: date | None

    @property
    def host(self) -> str | None:
        return hostname(self.source_url) if self.source_url else None


@dataclass
class EvidencePack:
    subjects: dict[str, Subject]
    evidence: dict[str, EvidenceRef]
    by_id: dict[uuid.UUID, EvidenceRef] = field(init=False)

    def __post_init__(self) -> None:
        self.by_id = {e.id: e for e in self.evidence.values()}

    def subject_alias(self, competitor_id: uuid.UUID | None) -> str | None:
        for a, sub in self.subjects.items():
            if sub.competitor_id == competitor_id:
                return a
        return None

    def resolve(self, aliases: Iterable[str], *, subject: str | None = None) -> list[EvidenceRef]:
        out: list[EvidenceRef] = []
        for a in aliases:
            ref = self.evidence.get(a.strip().upper())
            if ref is not None and (subject is None or ref.subject == subject) and ref not in out:
                out.append(ref)
        return out

    def for_subject(self, alias: str) -> list[EvidenceRef]:
        return [e for e in self.evidence.values() if e.subject == alias]


def _clip(text: str, limit: int = EXCERPT_CHARS) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def build_pack(subjects: Sequence[Subject], rows: Sequence[Any], *, max_items: int) -> EvidencePack:
    """Pick up to ``max_items`` evidence rows, balanced across subjects (round-robin,
    highest confidence first) so one well-covered competitor can't crowd out others."""
    alias_of = {sub.competitor_id: sub.alias for sub in subjects}
    queues: dict[str, list[Any]] = defaultdict(list)
    for r in sorted(rows, key=lambda r: (-float(r.confidence), str(r.id))):
        a = alias_of.get(r.competitor_id)
        if a is not None:
            queues[a].append(r)
    picked: list[tuple[str, Any]] = []
    while len(picked) < max_items and any(queues.values()):
        for a in [sub.alias for sub in subjects]:
            if queues[a] and len(picked) < max_items:
                picked.append((a, queues[a].pop(0)))
    evidence = {}
    for i, (a, r) in enumerate(picked, start=1):
        alias = f"E{i}"
        evidence[alias] = EvidenceRef(
            alias=alias,
            id=r.id,
            subject=a,
            category=r.category,
            excerpt=_clip(r.claim),
            source_url=r.source_url,
            source_type=r.source_type,
            confidence=float(r.confidence),
            publication_date=r.publication_date,
        )
    return EvidencePack(subjects={sub.alias: sub for sub in subjects}, evidence=evidence)


# --- Quote checks ------------------------------------------------------------------------

_QUOTES = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "-",
        "\u2026": "...",
    }
)


def _norm(text: str) -> str:
    return " ".join(text.translate(_QUOTES).lower().split())


def quote_in(quote: str | None, refs: Sequence[EvidenceRef]) -> EvidenceRef | None:
    if not quote:
        return None
    q = _norm(quote).strip(" .\"'…")
    if len(q) < 6:
        return None
    for ref in refs:
        if q in _norm(ref.excerpt):
            return ref
    return None


def number_in(number: float, text: str) -> bool:
    candidates = {f"{number:g}", f"{number:.2f}", f"{number:,.0f}", f"{number:,.2f}"}
    if float(number).is_integer():
        candidates |= {str(int(number)), f"{int(number):,}"}
    for c in candidates:
        if re.search(rf"(?<![\d.]){re.escape(c)}(?![\d])", text):
            return True
    return False


# --- Stage validation ------------------------------------------------------------------


@dataclass
class ValidObservation:
    subject: str
    dimension: str
    metric_key: str
    value_text: str | None
    value_number: float | None
    unit: str | None
    claim_type: str
    quote: str
    evidence: list[EvidenceRef]

    @property
    def normalized(self) -> float | None:
        return normalized_score(self.value_number, self.unit)

    def as_value(self) -> dict[str, Any]:
        return {
            "text": self.value_text,
            "number": self.value_number,
            "unit": self.unit,
            "claim_type": self.claim_type,
            "quote": self.quote,
            "verification": "unverified",
        }


@dataclass
class ExtractionResult:
    accepted: list[ValidObservation]
    unavailable: dict[str, str]  # dimension -> reason
    rejected: list[dict[str, str]]


def _metric_key(raw: str) -> str:
    key = re.sub(r"[^a-z0-9]+", "_", raw.lower()).strip("_")[:60]
    return key or "value"


def validate_extraction(out: s.Extraction, subject: str, pack: EvidencePack) -> ExtractionResult:
    accepted: list[ValidObservation] = []
    rejected: list[dict[str, str]] = []
    unavailable = {u.dimension: u.reason[:300] for u in out.unavailable}
    for o in out.observations:
        refs = pack.resolve(o.evidence_ids, subject=subject)
        has_value = o.value_text not in (None, "") or o.value_number is not None
        if not has_value:
            unavailable.setdefault(o.dimension, "Not stated in the available evidence.")
            continue
        support = quote_in(o.supporting_quote, refs)
        if support is None:
            rejected.append({"metric": o.metric_key, "reason": "quote_not_found_in_cited_evidence"})
            continue
        if o.value_number is not None and not number_in(o.value_number, o.supporting_quote or ""):
            rejected.append({"metric": o.metric_key, "reason": "number_not_in_quote"})
            continue
        accepted.append(
            ValidObservation(
                subject=subject,
                dimension=o.dimension,
                metric_key=_metric_key(o.metric_key),
                value_text=(o.value_text or None) and o.value_text[:500],
                value_number=o.value_number,
                unit=(o.unit or None) and o.unit[:50],
                claim_type=o.claim_type,
                quote=(o.supporting_quote or "")[:500],
                evidence=refs,
            )
        )
    covered = {a.dimension for a in accepted}
    unavailable = {d: r for d, r in unavailable.items() if d not in covered}
    return ExtractionResult(accepted=accepted, unavailable=unavailable, rejected=rejected)


def _ids(refs: Sequence[EvidenceRef]) -> list[str]:
    return [str(r.id) for r in refs]


def _competitor_ids(aliases: Iterable[str], pack: EvidencePack) -> list[str]:
    out = []
    for a in aliases:
        sub = pack.subjects.get(a.strip().upper())
        if sub is not None and sub.competitor_id is not None and str(sub.competitor_id) not in out:
            out.append(str(sub.competitor_id))
    return out


@dataclass
class ValidGapAnalysis:
    summary: str
    comparisons: list[dict[str, Any]]
    gaps: list[dict[str, Any]]
    opportunities: list[dict[str, Any]]
    unavailable_data: list[dict[str, str]]
    evidence: dict[uuid.UUID, EvidenceRef]
    gap_evidence: dict[str, list[EvidenceRef]]


def validate_gap_analysis(out: s.GapAnalysisOutput, pack: EvidencePack) -> ValidGapAnalysis:
    used: dict[uuid.UUID, EvidenceRef] = {}

    def take(aliases: Iterable[str]) -> list[EvidenceRef]:
        refs = pack.resolve(aliases)
        used.update({r.id: r for r in refs})
        return refs

    comparisons = []
    for c in out.comparisons:
        refs = take(c.evidence_ids)
        positions = []
        for p in c.competitor_positions:
            ids = _competitor_ids([p.competitor_id], pack)
            if ids:
                positions.append({"competitor_id": ids[0], "position": p.position[:1000]})
        comparisons.append(
            {
                "dimension": c.dimension,
                "company_position": c.company_position[:1000],
                "competitor_positions": positions,
                "data_available": c.data_available
                if refs or c.data_available == "none"
                else "none",
                "evidence_ids": _ids(refs),
                "statement_type": "interpretation",
            }
        )
    gaps, gap_evidence, seen = [], {}, set()
    for g in out.gaps:
        key = g.key.strip().lower()[:20] or f"g{len(gaps) + 1}"
        if key in seen:
            continue
        seen.add(key)
        refs = take(g.evidence_ids)
        gap_evidence[key] = refs
        gaps.append(
            {
                "key": key,
                "dimension": g.dimension,
                "title": g.title[:300],
                "description": g.description[:3000],
                "severity": g.severity,
                # Unsupported by cited evidence → it can only be a hypothesis.
                "statement_type": g.statement_type if refs else "hypothesis",
                "evidence_backed": bool(refs),
                "competitor_ids": _competitor_ids(g.competitor_ids, pack),
                "evidence_ids": _ids(refs),
            }
        )
    opportunities = []
    for o in out.opportunities:
        refs = take(o.evidence_ids)
        related = [k.strip().lower() for k in o.related_gap_keys if k.strip().lower() in seen]
        opportunities.append(
            {
                "key": o.key.strip().lower()[:20],
                "title": o.title[:300],
                "description": o.description[:3000],
                "related_gap_keys": related,
                "statement_type": o.statement_type if refs else "hypothesis",
                "evidence_backed": bool(refs),
                "evidence_ids": _ids(refs),
            }
        )
    return ValidGapAnalysis(
        summary=out.summary[:5000],
        comparisons=comparisons,
        gaps=gaps,
        opportunities=opportunities,
        unavailable_data=[
            {"dimension": m.dimension, "description": m.description[:500]}
            for m in out.unavailable_data
        ],
        evidence=used,
        gap_evidence=gap_evidence,
    )


@dataclass
class ValidRecommendation:
    values: dict[str, Any]
    evidence: list[EvidenceRef]


def _list(items: Sequence[str], limit: int = 12, chars: int = 500) -> list[str]:
    return [i.strip()[:chars] for i in items if i and i.strip()][:limit]


def validate_strategy(
    out: s.StrategyOutput, pack: EvidencePack, gaps: ValidGapAnalysis, *, limit: int
) -> list[ValidRecommendation]:
    known_gaps = {g["key"] for g in gaps.gaps}
    result: list[ValidRecommendation] = []
    titles: set[str] = set()
    for d in out.recommendations:
        title = d.title.strip()[:300]
        if not title or title.lower() in titles:
            continue
        titles.add(title.lower())
        gap_keys = [k.strip().lower() for k in d.gap_keys if k.strip().lower() in known_gaps]
        refs = pack.resolve(d.evidence_ids)
        for k in gap_keys:  # a recommendation inherits the evidence of the gaps it addresses
            refs += [r for r in gaps.gap_evidence.get(k, []) if r not in refs]
        hosts = {r.host for r in refs if r.host}
        confidence = evidence_confidence([r.confidence for r in refs], len(hosts))
        result.append(
            ValidRecommendation(
                values={
                    "title": title,
                    "description": d.description.strip()[:10000] or title,
                    "rationale": d.rationale[:10000],
                    "opportunity": d.opportunity[:5000],
                    "recommended_actions": _list(d.recommended_actions),
                    "expected_business_impact": d.expected_business_impact[:5000],
                    "implementation_difficulty": d.implementation_difficulty,
                    "time_horizon": d.time_horizon,
                    "required_resources": _list(d.required_resources),
                    "success_metrics": _list(d.success_metrics),
                    "expected_impact": clamp_score(d.expected_impact),
                    "feasibility": clamp_score(d.feasibility),
                    "strategic_fit": clamp_score(d.strategic_fit),
                    "evidence_confidence": confidence,
                    "evidence_ids": [r.id for r in refs],
                    "scoring_weights": {
                        "factor_sources": {
                            "expected_impact": "ai_estimate",
                            "feasibility": "ai_estimate",
                            "strategic_fit": "ai_estimate",
                            "evidence_confidence": "computed_from_cited_evidence",
                        },
                        "reasoning": {
                            "expected_impact": d.impact_reasoning[:2000],
                            "feasibility": d.feasibility_reasoning[:2000],
                            "strategic_fit": d.strategic_fit_reasoning[:2000],
                        },
                        "evidence": {"items": len(refs), "distinct_sources": len(hosts)},
                    },
                    "metadata": {
                        "gap_keys": gap_keys,
                        "statement_type": "interpretation" if refs else "hypothesis",
                        "evidence_backed": bool(refs),
                    },
                },
                evidence=refs,
            )
        )
        if len(result) >= limit:
            break
    return result
