"""Phase 6 end to end: research → analysis API → AnalysisAgent (scripted LLM) → Postgres,
with the real Hindsight SDK talking to the fake server."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Iterator
from decimal import Decimal
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.agents.research_agent import ResearchProviders
from app.api.deps import get_llm_provider, get_research_providers
from app.db.database import Database
from app.integrations.llm.types import LLMError, LLMResult
from app.intelligence import llm_schemas as s
from app.intelligence.scoring import priority
from app.memory.banks import bank_id_for, company_tag
from tests.conftest import as_headers, build_api_client, create_auth_user
from tests.test_api_research import FakeExtract, FakeSearch
from tests.test_rls import as_user

pytestmark = pytest.mark.db
V1 = "/api/v1"
PREFIX = "be-test"


class FakeLLM:
    """Answers from the evidence it is shown; also tries to fabricate, to prove the
    validators reject it. `fail` maps a schema name to an LLMError to raise."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.fail: dict[str, LLMError] = {}
        self.fail_once_for_subject: str | None = None

    async def generate(self, schema, *, instructions, input, max_output_tokens):  # noqa: ANN001, A002, ANN201
        doc = json.loads(input)
        self.calls.append({"schema": schema.__name__, "instructions": instructions, "doc": doc})
        if schema.__name__ in self.fail:
            raise self.fail[schema.__name__]
        if schema is s.Extraction:
            if self.fail_once_for_subject == doc["subject"]["alias"]:
                self.fail_once_for_subject = None
                raise LLMError("The AI provider is unavailable.", retryable=True)
            out = self._extraction(doc)
        elif schema is s.GapAnalysisOutput:
            out = self._gaps(doc)
        else:
            out = self._strategy(doc)
        return LLMResult(parsed=out, model="fake-model-1", input_tokens=100, output_tokens=50)

    async def close(self) -> None:
        return None

    @staticmethod
    def _extraction(doc: dict) -> s.Extraction:
        ev = doc["evidence"][0]
        return s.Extraction(
            observations=[
                s.Observation(
                    dimension="marketing_positioning",
                    metric_key="headline",
                    value_text=ev["text"][:40],
                    value_number=None,
                    unit=None,
                    claim_type="fact",
                    evidence_ids=[ev["id"]],
                    supporting_quote=ev["text"][:30],
                ),
                s.Observation(  # fabricated: not in any excerpt
                    dimension="pricing",
                    metric_key="price",
                    value_text="$1/month",
                    value_number=1,
                    unit="USD/month",
                    claim_type="fact",
                    evidence_ids=[ev["id"]],
                    supporting_quote="Everything costs $1 per month",
                ),
            ],
            unavailable=[s.UnavailableDimension(dimension="financials", reason="no filings")],
        )

    @staticmethod
    def _gaps(doc: dict) -> s.GapAnalysisOutput:
        first = doc["evidence"][0]["id"]
        comp = doc["competitors"][0]["id"]
        return s.GapAnalysisOutput(
            summary="Competitors are more visible.",
            comparisons=[
                s.Comparison(
                    dimension="marketing_positioning",
                    company_position="smaller",
                    competitor_positions=[
                        s.CompetitorPosition(competitor_id=comp, position="leader")
                    ],
                    data_available="partial",
                    evidence_ids=[first],
                )
            ],
            gaps=[
                s.Gap(
                    key="visibility",
                    dimension="marketing_positioning",
                    title="Visibility gap",
                    description="d",
                    severity="high",
                    statement_type="interpretation",
                    competitor_ids=[comp],
                    evidence_ids=[first],
                ),
                s.Gap(
                    key="pricing_unknown",
                    dimension="pricing",
                    title="Pricing unclear",
                    description="d",
                    severity="medium",
                    statement_type="interpretation",
                    competitor_ids=[],
                    evidence_ids=["E999"],
                ),  # bogus → hypothesis
            ],
            opportunities=[
                s.Opportunity(
                    key="o1",
                    title="Content",
                    description="d",
                    related_gap_keys=["visibility"],
                    statement_type="interpretation",
                    evidence_ids=[first],
                )
            ],
            unavailable_data=[s.MissingData(dimension="financials", description="no revenue")],
        )

    @staticmethod
    def _strategy(doc: dict) -> s.StrategyOutput:
        def rec(title, gap, impact, feas, fit):  # noqa: ANN001, ANN202
            return s.RecommendationDraft(
                title=title,
                description="d",
                rationale="r",
                opportunity="o",
                gap_keys=[gap],
                recommended_actions=["step"],
                expected_business_impact="x",
                implementation_difficulty="low",
                time_horizon="0-3 months",
                required_resources=["team"],
                success_metrics=["m"],
                expected_impact=impact,
                impact_reasoning="r",
                feasibility=feas,
                feasibility_reasoning="r",
                strategic_fit=fit,
                strategic_fit_reasoning="r",
                evidence_ids=[],
            )

        return s.StrategyOutput(
            recommendations=[
                rec("Test pricing", "pricing_unknown", 90, 90, 90),
                rec("Launch content programme", "visibility", 80, 60, 70),
            ]
        )


@pytest.fixture
def llm() -> FakeLLM:
    return FakeLLM()


@pytest.fixture
def make_client(migrated_db, fake_hindsight, llm) -> Iterator[Callable[..., TestClient]]:  # noqa: ANN001
    clients: list[TestClient] = []

    def factory(*, with_llm: bool = True, **settings: Any) -> TestClient:
        settings.setdefault("hindsight_base_url", fake_hindsight.url)
        settings.setdefault("hindsight_api_key", "hk-test")
        settings.setdefault("hindsight_bank_prefix", PREFIX)
        client = build_api_client(migrated_db["app_url"], **settings)
        research = ResearchProviders(FakeSearch(), FakeExtract())
        client.app.dependency_overrides[get_research_providers] = lambda: research
        client.app.dependency_overrides[get_llm_provider] = lambda: llm if with_llm else None
        client.__enter__()
        clients.append(client)
        return client

    yield factory
    for c in clients:
        c.__exit__(None, None, None)


@pytest_asyncio.fixture
async def users(superuser: asyncpg.Connection) -> dict[str, uuid.UUID]:
    return {n: await create_auth_user(superuser) for n in ("owner", "viewer", "rival")}


def onboard(
    client: TestClient, owner: uuid.UUID, name: str = "Northwind", viewer: uuid.UUID | None = None
) -> dict[str, Any]:
    co = client.post(
        f"{V1}/companies",
        headers=as_headers(owner),
        json={
            "name": name,
            "industry": "e-commerce",
            "country": "India",
            "website": f"https://{name.lower()}.example",
            "competitors": [
                {
                    "name": f"{name}Rival",
                    "website": f"https://{name.lower()}-rival.example",
                    "relationship_type": "market_leader",
                },
                {"name": f"{name}Quiet", "relationship_type": "indirect"},
            ],
        },
    ).json()
    if viewer:
        client.post(
            f"{V1}/companies/{co['id']}/members",
            headers=as_headers(owner),
            json={"user_id": str(viewer), "role": "viewer"},
        )
    return co


def research(client: TestClient, co: dict, owner: uuid.UUID) -> dict:
    r = client.post(f"{V1}/companies/{co['id']}/research", json={}, headers=as_headers(owner))
    assert r.status_code == 202, r.text
    run = client.get(f"{V1}/research/{r.json()['id']}", headers=as_headers(owner)).json()
    assert run["status"] in ("completed", "partially_completed"), run
    return run


def analyse(client: TestClient, co: dict, user: uuid.UUID, **body: Any):  # noqa: ANN201
    return client.post(f"{V1}/companies/{co['id']}/analyses", json=body, headers=as_headers(user))


def finished(client: TestClient, analysis_id: str, user: uuid.UUID) -> dict:
    r = client.get(f"{V1}/analyses/{analysis_id}", headers=as_headers(user))
    assert r.status_code == 200, r.text
    return r.json()


# --- Happy path ----------------------------------------------------------------------------


def test_full_analysis(make_client, users, llm, fake_hindsight) -> None:  # noqa: ANN001
    client = make_client()
    owner, viewer = users["owner"], users["viewer"]
    co = onboard(client, owner, viewer=viewer)
    run = research(client, co, owner)

    resp = analyse(client, co, owner, max_recommendations=3)
    assert resp.status_code == 202, resp.text
    assert resp.json()["status"] == "queued"
    a = finished(client, resp.json()["id"], viewer)
    assert a["status"] == "completed", a
    assert a["research_run_id"] == run["id"] and a["model"] == "fake-model-1"
    assert a["summary"] == "Competitors are more visible." and "unverified" in a["notice"]

    # Validators: fabricated observation rejected, bogus citation downgraded.
    ext = a["stats"]["extraction"]
    assert ext["observations_accepted"] >= 1
    assert ext["observations_rejected"] == ext["observations_accepted"]
    assert {r["reason"] for r in ext["rejections"]} == {"quote_not_found_in_cited_evidence"}
    gaps = {g["key"]: g for g in a["gaps"]}
    assert gaps["visibility"]["evidence_backed"] and gaps["visibility"]["evidence_ids"]
    assert gaps["pricing_unknown"]["statement_type"] == "hypothesis"
    assert not gaps["pricing_unknown"]["evidence_backed"]
    assert a["evidence_ids"] and a["framework"]["unavailable_data"][0]["dimension"] == "financials"
    assert {x["alias"] for x in a["framework"]["subjects"]} >= {"SELF", "C1"}
    assert a["stats"]["llm"]["calls"] == ext["subjects"] + 2

    # Recommendations: DB priority = Python formula; evidence-free one scores 0 confidence.
    recs = client.get(
        f"{V1}/companies/{co['id']}/recommendations", headers=as_headers(viewer)
    ).json()["items"]
    assert len(recs) == 2
    assert [float(r["priority_score"]) for r in recs] == sorted(
        (float(r["priority_score"]) for r in recs), reverse=True
    )
    for r in recs:
        assert Decimal(r["priority_score"]) == priority(
            r["expected_impact"], r["feasibility"], r["evidence_confidence"], r["strategic_fit"]
        )
        assert r["scoring_weights"]["formula"] and r["source"] == "ai"
        assert r["status"] == "proposed" and r["gap_analysis_id"] == a["id"]
    by_title = {r["title"]: r for r in recs}
    content, pricing = by_title["Launch content programme"], by_title["Test pricing"]
    assert Decimal(content["evidence_confidence"]) > 0 and content["evidence_ids"]
    assert Decimal(pricing["evidence_confidence"]) == 0
    assert pricing["metadata"]["statement_type"] == "hypothesis"
    # Strong factors cannot outrank evidence on confidence alone: 0.2 × 0 here.
    assert Decimal(pricing["priority_score"]) == priority(90, 90, 0, 90)
    one = client.get(f"{V1}/recommendations/{content['id']}", headers=as_headers(viewer))
    assert one.status_code == 200 and one.json()["title"] == content["title"]

    # Benchmarks: accepted cells cite evidence; no-evidence competitor reported unavailable.
    bm = client.get(f"{V1}/companies/{co['id']}/benchmarks", headers=as_headers(viewer)).json()
    rows = {row["competitor_name"]: row for row in bm["competitors"]}
    cells = [c for row in rows.values() for cs in row["dimensions"].values() for c in cs]
    assert any(c["available"] and c["evidence_ids"] for c in cells)
    assert all(c["value"] is None for c in cells if not c["available"])
    for row in rows.values():  # "financials" reported unavailable, never as a zero
        (fin,) = row["dimensions"]["financials"]
        assert not fin["available"] and fin["value"] is None and fin["normalized_score"] is None
    assert all((c["value"] or {}).get("verification", "unverified") == "unverified" for c in cells)

    # Memory: analysis retained as AI interpretation in this company's bank only.
    bank = bank_id_for(PREFIX, uuid.UUID(co["id"]))
    retains = [c for c in fake_hindsight.calls("retain") if c["bank_id"] == bank]
    kinds = {t for c in retains for i in c["body"]["items"] for t in i["tags"]}
    assert {
        "kind:analysis_summary",
        "kind:recommendation",
        company_tag(uuid.UUID(co["id"])),
    } <= kinds
    assert a["stats"]["memory"]["status"] == "retained"
    assert a["memory_context"]["status"] in ("used", "empty")

    listed = client.get(f"{V1}/companies/{co['id']}/analyses", headers=as_headers(viewer)).json()
    assert [x["id"] for x in listed["items"]] == [a["id"]]


def test_second_analysis_recalls_memory_and_inputs_stay_in_tenant(  # noqa: ANN001
    make_client, users, llm
) -> None:
    client = make_client()
    a_co = onboard(client, users["owner"], "Northwind")
    b_co = onboard(client, users["rival"], "Contoso")
    research(client, a_co, users["owner"])
    research(client, b_co, users["rival"])

    assert analyse(client, a_co, users["owner"]).status_code == 202
    first_b = len(llm.calls)
    second = analyse(client, b_co, users["rival"])
    assert finished(client, second.json()["id"], users["rival"])["status"] == "completed"

    b_inputs = json.dumps([c["doc"] for c in llm.calls[first_b:]]) + "".join(
        c["instructions"] for c in llm.calls[first_b:]
    )
    assert "Northwind" not in b_inputs and a_co["id"] not in b_inputs
    assert "Contoso" in b_inputs

    # A's second analysis sees A's earlier analysis in memory, flagged as non-citable history.
    again = analyse(client, a_co, users["owner"])
    a2 = finished(client, again.json()["id"], users["owner"])
    assert a2["memory_context"]["status"] == "used"
    assert {i["provenance"] for i in a2["memory_context"]["items"]} & {"ai_interpretation"}
    gap_doc = [c["doc"] for c in llm.calls if c["schema"] == "GapAnalysisOutput"][-1]
    assert gap_doc["historical_memory"] and "Contoso" not in json.dumps(gap_doc)


# --- Failure modes -------------------------------------------------------------------------


def test_gap_failure_fails_run(make_client, users, llm) -> None:  # noqa: ANN001
    client = make_client()
    co = onboard(client, users["owner"])
    research(client, co, users["owner"])
    llm.fail["GapAnalysisOutput"] = LLMError("The AI provider is unavailable.", retryable=True)
    a = finished(client, analyse(client, co, users["owner"]).json()["id"], users["owner"])
    assert a["status"] == "failed"
    assert a["error_message"] == "Gap analysis failed: The AI provider is unavailable."
    recs = client.get(
        f"{V1}/companies/{co['id']}/recommendations", headers=as_headers(users["owner"])
    ).json()
    assert recs["items"] == []
    # The failed run no longer blocks a new one.
    del llm.fail["GapAnalysisOutput"]
    assert analyse(client, co, users["owner"]).status_code == 202


def test_strategy_failure_keeps_gaps(make_client, users, llm) -> None:  # noqa: ANN001
    client = make_client()
    co = onboard(client, users["owner"])
    research(client, co, users["owner"])
    llm.fail["StrategyOutput"] = LLMError("The AI provider cut off its answer.")
    a = finished(client, analyse(client, co, users["owner"]).json()["id"], users["owner"])
    assert a["status"] == "partially_completed"
    assert a["error_message"].startswith("Strategy step failed:") and a["gaps"]
    assert a["stats"]["recommendations"] == 0


def test_one_extraction_failure_is_partial(make_client, users, llm) -> None:  # noqa: ANN001
    client = make_client()
    co = onboard(client, users["owner"])
    research(client, co, users["owner"])
    llm.fail_once_for_subject = "C1"
    a = finished(client, analyse(client, co, users["owner"]).json()["id"], users["owner"])
    assert a["status"] == "partially_completed" and a["stats"]["extraction"]["failed"] == 1
    assert any(e["stage"] == "extraction" for e in a["stats"]["errors"])
    assert a["gaps"]


# --- Preconditions and access --------------------------------------------------------------


def test_preconditions(make_client, users, llm) -> None:  # noqa: ANN001
    client = make_client()
    owner = users["owner"]
    co = onboard(client, owner)

    r = analyse(client, co, owner)
    assert r.status_code == 422 and "research" in r.json()["error"]["message"].lower()

    no_llm = make_client(with_llm=False)
    r = analyse(no_llm, co, owner)
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "integration_not_configured"

    other = onboard(client, users["rival"], "Contoso")
    other_run = research(client, other, users["rival"])
    r = analyse(client, co, owner, research_run_id=other_run["id"])
    assert r.status_code == 422

    research(client, co, owner)
    llm.fail["GapAnalysisOutput"] = LLMError("x")  # keep runs short
    for _ in range(2):
        assert analyse(client, co, owner).status_code == 202
    capped = make_client(analysis_max_runs_per_day=2)
    r = analyse(capped, co, owner)
    assert r.status_code == 429


async def test_conflict_while_active(make_client, users, superuser) -> None:  # noqa: ANN001
    client = make_client()
    co = onboard(client, users["owner"])
    run = research(client, co, users["owner"])
    await superuser.execute(
        "insert into gap_analyses (company_id, research_run_id, status) values ($1, $2, 'running')",
        uuid.UUID(co["id"]),
        uuid.UUID(run["id"]),
    )
    r = analyse(client, co, users["owner"])
    assert r.status_code == 409 and "in progress" in r.json()["error"]["message"]


def test_roles_and_isolation(make_client, users) -> None:  # noqa: ANN001
    client = make_client()
    owner, viewer, rival = users["owner"], users["viewer"], users["rival"]
    co = onboard(client, owner, viewer=viewer)
    research(client, co, owner)
    assert analyse(client, co, viewer).status_code == 403
    a_id = analyse(client, co, owner).json()["id"]
    rec_id = client.get(
        f"{V1}/companies/{co['id']}/recommendations", headers=as_headers(owner)
    ).json()["items"][0]["id"]

    for path in (
        f"/analyses/{a_id}",
        f"/recommendations/{rec_id}",
        f"/companies/{co['id']}/benchmarks",
        f"/companies/{co['id']}/analyses",
        f"/companies/{co['id']}/recommendations",
        f"/analyses/{uuid.uuid4()}",
    ):
        r = client.get(V1 + path, headers=as_headers(rival))
        assert r.status_code == 404, (path, r.status_code)
    assert analyse(client, co, rival).status_code == 404


# --- Data API lock-down --------------------------------------------------------------------


async def test_authenticated_cannot_write_analysis_tables(make_client, users, migrated_db) -> None:  # noqa: ANN001
    client = make_client()
    owner = users["owner"]
    co = onboard(client, owner)
    research(client, co, owner)
    a_id = analyse(client, co, owner).json()["id"]

    db = Database(create_async_engine(migrated_db["app_url"], pool_size=2))
    try:
        for sql in (
            "update recommendations set priority_score = 100",
            "update gap_analyses set summary = 'forged'",
            "insert into recommendations (company_id, title, description) values (:c, 't', 'd')",
            "insert into competitor_snapshots (company_id, competitor_id, dimension, metric_key) "
            "select company_id, id, 'pricing', 'x' from competitors where company_id = :c",
        ):
            with pytest.raises(Exception, match="permission denied"):
                async with db.tenant_session(as_user(owner)) as sess:
                    await sess.execute(text(sql), {"c": co["id"]})
        async with db.tenant_session(as_user(owner)) as sess:
            n = (
                await sess.execute(
                    text("select count(*) from gap_analyses where id = :a"), {"a": a_id}
                )
            ).scalar()
        assert n == 1  # members can still read
        async with db.tenant_session(as_user(users["rival"])) as sess:
            n = (await sess.execute(text("select count(*) from recommendations"))).scalar()
        assert n == 0  # RLS hides other tenants
    finally:
        await db.dispose()


def test_unexpected_crash_fails_safely(make_client, users, llm) -> None:  # noqa: ANN001
    client = make_client()
    co = onboard(client, users["owner"])
    research(client, co, users["owner"])
    llm.fail["GapAnalysisOutput"] = RuntimeError("connection reset; key sk-live-SECRET")
    a = finished(client, analyse(client, co, users["owner"]).json()["id"], users["owner"])
    assert a["status"] == "failed"
    assert a["error_message"] == "Analysis failed due to an internal error."
    assert "SECRET" not in json.dumps(a)
    # The company can analyse again afterwards.
    del llm.fail["GapAnalysisOutput"]
    assert analyse(client, co, users["owner"]).status_code == 202
