"""Phase 6 units: scoring, grounding (anti-fabrication checks), and the OpenAI adapter
running the real SDK over a mock HTTP transport."""

from __future__ import annotations

import json
import uuid
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import httpx2
import pytest
from openai.lib._pydantic import to_strict_json_schema

from app.integrations.llm.types import LLMError
from app.integrations.openai_client import OpenAIProvider
from app.intelligence import llm_schemas as s
from app.intelligence.grounding import (
    SELF,
    Subject,
    build_pack,
    number_in,
    quote_in,
    validate_extraction,
    validate_gap_analysis,
    validate_strategy,
)
from app.intelligence.scoring import evidence_confidence, normalized_score, priority

C1_ID = uuid.uuid4()


# --- Scoring -------------------------------------------------------------------------------


def test_priority_formula() -> None:
    assert priority(80, 50, 40, 90) == Decimal("64.00")
    assert priority(100, 100, 100, 100) == Decimal("100.00")
    assert priority(0, 0, 0, 0) == Decimal("0.00")
    assert priority(33.3, 66.6, 12.5, 99.9) == Decimal("45.79")  # 13.32+19.98+2.5+9.99
    assert priority(80, None, 40, 90) is None  # never guessed


def test_evidence_confidence() -> None:
    assert evidence_confidence([], 0) == 0.0
    assert evidence_confidence([0.6, 0.4], 2) == 50.0
    assert evidence_confidence([0.6, 0.4], 1) == 37.5  # single source penalty
    assert evidence_confidence([1.5], 2) == 100.0  # clamped


def test_normalized_score_only_for_unambiguous_units() -> None:
    assert normalized_score(4.5, "rating_out_of_5") == 90.0
    assert normalized_score(7, "rating out of 10") == 70.0
    assert normalized_score(35, "percent") == 35.0
    assert normalized_score(39, "USD/month") is None
    assert normalized_score(150, "percent") is None
    assert normalized_score(None, "percent") is None


def test_schemas_are_strict_compatible() -> None:
    for model in (s.Extraction, s.GapAnalysisOutput, s.StrategyOutput):
        schema = to_strict_json_schema(model)
        assert schema["additionalProperties"] is False


# --- Grounding -----------------------------------------------------------------------------


def _ev(competitor_id, claim, conf=0.5, url="https://a.example/x", cat="pricing"):  # noqa: ANN001, ANN202
    return SimpleNamespace(
        id=uuid.uuid4(),
        competitor_id=competitor_id,
        claim=claim,
        confidence=Decimal(str(conf)),
        category=cat,
        source_url=url,
        source_type="web",
        publication_date=date(2026, 12, 1),
    )


SUBJECTS = [Subject(SELF, "Northwind", None, None), Subject("C1", "Amazon", C1_ID, "market_leader")]


def _pack():  # noqa: ANN202
    rows = [
        _ev(C1_ID, "Amazon Prime costs $14.99 a month in the US.", 0.6, "https://news.example/a"),
        _ev(
            C1_ID,
            "Amazon rated 4.2 out of 5 by 10,000 reviewers.",
            0.5,
            "https://rev.example/b",
            "customer_reviews",
        ),
        _ev(None, "Northwind delivers in 5 days on average.", 0.4, "https://nw.example/c"),
    ]
    return build_pack(SUBJECTS, rows, max_items=10), rows


def test_pack_balances_subjects_and_uses_aliases() -> None:
    rows = [_ev(C1_ID, f"claim {i}", 0.9) for i in range(10)] + [_ev(None, "own claim", 0.1)]
    pack = build_pack(SUBJECTS, rows, max_items=4)
    subjects = [e.subject for e in pack.evidence.values()]
    assert subjects.count(SELF) == 1 and subjects.count("C1") == 3  # low-confidence SELF kept
    assert list(pack.evidence) == ["E1", "E2", "E3", "E4"]
    assert (
        "x" * 700
        not in build_pack(SUBJECTS, [_ev(None, "x" * 700)], max_items=1).evidence["E1"].excerpt
    )


def test_quote_and_number_checks() -> None:
    pack, _ = _pack()
    refs = pack.for_subject("C1")
    assert quote_in("Prime costs $14.99 a month", refs) is not None
    assert quote_in("PRIME   costs $14.99 a MONTH", refs) is not None  # case/space-insensitive
    assert quote_in("Prime costs $9.99 a month", refs) is None
    assert quote_in("Amaz", refs) is None  # too short to mean anything
    assert number_in(14.99, "costs $14.99 a month")
    assert not number_in(4.99, "costs $14.99 a month")  # not a sub-match
    assert number_in(10000, "by 10,000 reviewers")
    assert not number_in(15, "costs $14.99 a month")


def _obs(**kw) -> s.Observation:  # noqa: ANN003
    base = dict(
        dimension="pricing",
        metric_key="Prime Monthly Price",
        value_text="$14.99/month",
        value_number=14.99,
        unit="USD/month",
        claim_type="fact",
        evidence_ids=["E1"],
        supporting_quote="Amazon Prime costs $14.99 a month",
    )
    return s.Observation(**{**base, **kw})


def test_validate_extraction_rejects_unsupported_values() -> None:
    pack, rows = _pack()
    alias = {e.id: a for a, e in pack.evidence.items()}
    e_price, e_rating, e_own = (alias[r.id] for r in rows)
    out = s.Extraction(
        observations=[
            _obs(evidence_ids=[e_price]),
            _obs(
                metric_key="fake",
                supporting_quote="Prime costs $9.99",
                value_number=9.99,
                evidence_ids=[e_price],
            ),
            _obs(metric_key="wrong_number", value_number=19.99, evidence_ids=[e_price]),
            _obs(
                metric_key="other_subject",
                evidence_ids=[e_own],
                supporting_quote="Northwind delivers in 5 days",
                value_number=5,
            ),
            _obs(metric_key="unknown_alias", evidence_ids=["E99"]),
            _obs(
                dimension="customer_reviews",
                metric_key="rating",
                value_text=None,
                value_number=4.2,
                unit="rating_out_of_5",
                evidence_ids=[e_rating],
                supporting_quote="rated 4.2 out of 5",
            ),
            _obs(
                dimension="partnerships",
                value_text=None,
                value_number=None,
                supporting_quote=None,
                evidence_ids=[],
            ),
        ],
        unavailable=[s.UnavailableDimension(dimension="financials", reason="no filings")],
    )
    res = validate_extraction(out, "C1", pack)
    assert [o.metric_key for o in res.accepted] == ["prime_monthly_price", "rating"]
    assert res.accepted[1].normalized == 84.0
    assert res.accepted[0].as_value()["verification"] == "unverified"
    assert [r["reason"] for r in res.rejected] == [
        "quote_not_found_in_cited_evidence",
        "number_not_in_quote",
        "quote_not_found_in_cited_evidence",
        "quote_not_found_in_cited_evidence",
    ]
    assert set(res.unavailable) == {"financials", "partnerships"}


def _gap_out(**kw) -> s.GapAnalysisOutput:  # noqa: ANN003
    base = dict(
        summary="Amazon leads on price.",
        comparisons=[
            s.Comparison(
                dimension="pricing",
                company_position="unknown",
                competitor_positions=[
                    s.CompetitorPosition(competitor_id="C1", position="cheap"),
                    s.CompetitorPosition(competitor_id="C9", position="?"),
                ],
                data_available="partial",
                evidence_ids=["E1", "E77"],
            )
        ],
        gaps=[
            s.Gap(
                key="G1",
                dimension="pricing",
                title="Price gap",
                description="d",
                severity="high",
                statement_type="interpretation",
                competitor_ids=["C1", "SELF"],
                evidence_ids=["E1"],
            ),
            s.Gap(
                key="g2",
                dimension="news",
                title="No press",
                description="d",
                severity="low",
                statement_type="interpretation",
                competitor_ids=[],
                evidence_ids=["E404"],
            ),
            s.Gap(
                key="g1",
                dimension="news",
                title="dup",
                description="d",
                severity="low",
                statement_type="hypothesis",
                competitor_ids=[],
                evidence_ids=[],
            ),
        ],
        opportunities=[
            s.Opportunity(
                key="o1",
                title="Bundle",
                description="d",
                related_gap_keys=["g1", "g9"],
                statement_type="interpretation",
                evidence_ids=[],
            )
        ],
        unavailable_data=[s.MissingData(dimension="financials", description="no revenue data")],
    )
    return s.GapAnalysisOutput(**{**base, **kw})


def test_validate_gap_analysis_maps_and_downgrades() -> None:
    pack, _ = _pack()
    v = validate_gap_analysis(_gap_out(), pack)
    (c,) = v.comparisons
    assert c["competitor_positions"] == [{"competitor_id": str(C1_ID), "position": "cheap"}]
    assert c["evidence_ids"] == [str(pack.evidence["E1"].id)]
    g1, g2 = v.gaps  # duplicate key dropped
    assert g1["key"] == "g1" and g1["competitor_ids"] == [str(C1_ID)] and g1["evidence_backed"]
    assert g1["statement_type"] == "interpretation"
    assert g2["statement_type"] == "hypothesis" and not g2["evidence_backed"]  # bogus citation
    (o,) = v.opportunities
    assert o["related_gap_keys"] == ["g1"] and o["statement_type"] == "hypothesis"
    assert set(v.evidence) == {pack.evidence["E1"].id}


def _draft(**kw) -> s.RecommendationDraft:  # noqa: ANN003
    base = dict(
        title="Match Prime pricing",
        description="desc",
        rationale="why",
        opportunity="opp",
        gap_keys=["g1"],
        recommended_actions=["a", " ", "b"],
        expected_business_impact="more",
        implementation_difficulty="medium",
        time_horizon="3-6 months",
        required_resources=["team"],
        success_metrics=["conversion"],
        expected_impact=150,
        impact_reasoning="r",
        feasibility=-5,
        feasibility_reasoning="r",
        strategic_fit=70,
        strategic_fit_reasoning="r",
        evidence_ids=["E2"],
    )
    return s.RecommendationDraft(**{**base, **kw})


def test_validate_strategy_computes_confidence_and_clamps() -> None:
    pack, _ = _pack()
    gaps = validate_gap_analysis(_gap_out(), pack)
    out = s.StrategyOutput(
        recommendations=[
            _draft(),
            _draft(title="match prime PRICING"),  # duplicate title
            _draft(title="Unsupported idea", gap_keys=["g404"], evidence_ids=["E404"]),
            _draft(title="Over limit"),
        ]
    )
    recs = validate_strategy(out, pack, gaps, limit=2)
    assert [r.values["title"] for r in recs] == ["Match Prime pricing", "Unsupported idea"]
    first, second = (r.values for r in recs)
    assert first["expected_impact"] == 100 and first["feasibility"] == 0  # clamped
    # E2 (C1 price, 0.6) + E1 inherited from gap g1 (SELF, 0.4): 2 sources → 50.0
    assert first["evidence_confidence"] == 50.0
    assert {str(i) for i in first["evidence_ids"]} == {
        str(pack.evidence[a].id) for a in ("E1", "E2")
    }
    assert first["recommended_actions"] == ["a", "b"]
    assert first["scoring_weights"]["factor_sources"]["evidence_confidence"] == (
        "computed_from_cited_evidence"
    )
    assert first["metadata"] == {
        "gap_keys": ["g1"],
        "statement_type": "interpretation",
        "evidence_backed": True,
    }
    assert second["evidence_confidence"] == 0.0 and second["metadata"]["statement_type"] == (
        "hypothesis"
    )


# --- OpenAI adapter (real SDK, mock transport) ----------------------------------------------


def _response(
    payload: Any,
    *,
    status: str = "completed",
    content_type: str = "output_text",
    incomplete: dict | None = None,
) -> dict:
    content = (
        {"type": "output_text", "text": json.dumps(payload), "annotations": []}
        if content_type == "output_text"
        else {"type": "refusal", "refusal": "I can't help with that."}
    )
    return {
        "id": "resp_1",
        "object": "response",
        "created_at": 1765900000,
        "model": "test-model-2026",
        "status": status,
        "incomplete_details": incomplete,
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
        "output": [
            {
                "type": "message",
                "id": "msg_1",
                "role": "assistant",
                "status": "completed",
                "content": [content],
            }
        ],
        "usage": {
            "input_tokens": 120,
            "output_tokens": 45,
            "total_tokens": 165,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens_details": {"reasoning_tokens": 0},
        },
    }


def _provider(handler) -> tuple[OpenAIProvider, list[httpx2.Request]]:  # noqa: ANN001
    seen: list[httpx2.Request] = []

    def wrapped(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return handler(request)

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(wrapped))
    return OpenAIProvider(
        "sk-test", "test-model", timeout_seconds=5, max_retries=0, http_client=client
    ), seen


EXTRACTION = {"observations": [], "unavailable": [{"dimension": "pricing", "reason": "none"}]}


async def test_openai_round_trip() -> None:
    provider, seen = _provider(lambda r: httpx2.Response(200, json=_response(EXTRACTION)))
    res = await provider.generate(
        s.Extraction, instructions="RULES", input="DOC", max_output_tokens=900
    )
    assert res.parsed.unavailable[0].dimension == "pricing"
    assert (res.model, res.input_tokens, res.output_tokens) == ("test-model-2026", 120, 45)
    (req,) = seen
    assert req.url.path.endswith("/responses") and req.headers["authorization"] == "Bearer sk-test"
    body = json.loads(req.content)
    assert body["model"] == "test-model" and body["instructions"] == "RULES"
    assert body["input"] == "DOC" and body["store"] is False and body["max_output_tokens"] == 900
    fmt = body["text"]["format"]
    assert fmt["type"] == "json_schema" and fmt["strict"] is True and fmt["name"] == "Extraction"
    await provider.close()


@pytest.mark.parametrize(
    ("status", "fragment", "retryable"),
    [
        (401, "credentials", False),
        (403, "credentials", False),
        (429, "rate limiting", True),
        (400, "refused", False),
        (500, "returned an error", True),
    ],
)
async def test_openai_errors_are_sanitised(status: int, fragment: str, retryable: bool) -> None:
    provider, _ = _provider(
        lambda r: httpx2.Response(
            status, json={"error": {"message": "SECRET-DETAIL sk-live-123", "type": "x"}}
        )
    )
    with pytest.raises(LLMError) as err:
        await provider.generate(s.Extraction, instructions="i", input="d", max_output_tokens=900)
    assert fragment in err.value.message and err.value.retryable is retryable
    assert "SECRET" not in err.value.message and err.value.details == {"integration": "openai"}
    await provider.close()


async def test_openai_refusal_incomplete_and_unreachable() -> None:
    provider, _ = _provider(
        lambda r: httpx2.Response(200, json=_response(None, content_type="refusal"))
    )
    with pytest.raises(LLMError, match="declined"):
        await provider.generate(s.Extraction, instructions="i", input="d", max_output_tokens=900)
    provider, _ = _provider(
        lambda r: httpx2.Response(
            200,
            json=_response(
                EXTRACTION, status="incomplete", incomplete={"reason": "max_output_tokens"}
            ),
        )
    )
    with pytest.raises(LLMError, match="incomplete|cut off"):
        await provider.generate(s.Extraction, instructions="i", input="d", max_output_tokens=900)

    def down(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    provider, _ = _provider(down)
    with pytest.raises(LLMError, match="unavailable") as err:
        await provider.generate(s.Extraction, instructions="i", input="d", max_output_tokens=900)
    assert err.value.retryable
