"""LIVE tests against the real Hindsight Cloud API (not the fake server).

Opt-in, because they use real credits (a few cents per run):

    HINDSIGHT_LIVE_TESTS=1 HINDSIGHT_API_URL=https://api.hindsight.ai \\
    HINDSIGHT_API_KEY=hsk_... TEST_DATABASE_ADMIN_URL=postgresql://... \\
    pytest tests/test_live_hindsight.py

(In the development environment the key is injected by the network proxy, so
HINDSIGHT_API_KEY may be any placeholder.) Every bank uses a fresh prefix and is deleted at
the end, and the test checks nothing with that prefix is left behind.

Research sources are deterministic stand-ins (Tavily/Firecrawl are not under test here);
everything stored and recalled goes through the real SDK to Hindsight Cloud.
"""

from __future__ import annotations

import os
import uuid
from typing import Any

import pytest

from app.agents.research_agent import ResearchProviders
from app.api.deps import get_research_providers
from app.integrations.hindsight_client import HindsightMemoryProvider
from app.integrations.research.types import SearchHit
from app.memory.banks import bank_id_for
from tests.conftest import as_headers, build_api_client, create_auth_user
from tests.test_api_research import FakeSearch

LIVE = os.environ.get("HINDSIGHT_LIVE_TESTS") == "1"
URL = os.environ.get("HINDSIGHT_API_URL") or os.environ.get("HINDSIGHT_BASE_URL")
KEY = os.environ.get("HINDSIGHT_API_KEY") or "injected-by-proxy"
pytestmark = [
    pytest.mark.db,
    pytest.mark.skipif(
        not (LIVE and URL), reason="set HINDSIGHT_LIVE_TESTS=1 and HINDSIGHT_API_URL"
    ),
]
V1 = "/api/v1"
# A fact that exists nowhere else, so recalling it proves it came from this test's memory.
FACT = "Rivalco launched its Starter plan at 19 dollars per month for small retailers in Pune"


def sources(query: str) -> list[SearchHit]:
    slug = uuid.uuid5(uuid.NAMESPACE_URL, query).hex[:10]
    return [
        SearchHit(
            url=f"https://news-{slug}.example/rivalco-starter-plan",
            title="Rivalco pricing update",
            excerpt=f"{FACT}. Analysts expect the move to pressure local competitors.",
            relevance=0.9,
            publication_date=None,
            provider="tavily",
        )
    ]


def session(app_url: str, prefix: str):  # noqa: ANN201
    """One "session": a fresh app instance with its own Hindsight SDK client."""
    client = build_api_client(
        app_url,
        hindsight_base_url=URL,
        hindsight_api_key=KEY,
        hindsight_bank_prefix=prefix,
        memory_confirm_seconds=180,
    )
    research = ResearchProviders(FakeSearch(sources), None)
    client.app.dependency_overrides[get_research_providers] = lambda: research
    return client


def research(client, company: dict, user: uuid.UUID) -> dict[str, Any]:  # noqa: ANN001
    r = client.post(
        f"{V1}/companies/{company['id']}/research",
        headers=as_headers(user),
        json={"categories": ["pricing"], "include_website_extraction": False},
    )
    assert r.status_code == 202, r.text
    run = client.get(f"{V1}/research/{r.json()['id']}", headers=as_headers(user)).json()
    assert run["status"] == "completed", run
    return run


def recall(client, company: dict, user: uuid.UUID, query: str):  # noqa: ANN001, ANN201
    return client.post(
        f"{V1}/companies/{company['id']}/memory/recall",
        headers=as_headers(user),
        json={"query": query, "kinds": ["research_evidence"]},
    )


def mentions_fact(text: str) -> bool:
    t = text.lower()
    return "starter" in t and "19" in t


async def test_memory_persists_across_sessions_and_is_isolated(migrated_db, superuser) -> None:  # noqa: ANN001
    prefix = f"be-live-{uuid.uuid4().hex[:8]}"
    user_a, user_b = await create_auth_user(superuser), await create_auth_user(superuser)
    probe = HindsightMemoryProvider(URL, KEY, timeout_seconds=60)
    try:
        # --- Session 1: user A researches a company; memory is stored and confirmed. ----
        with session(migrated_db["app_url"], prefix) as s1:
            ready = s1.get("/health/ready").json()
            assert ready["checks"]["memory"] == "ok", ready
            assert ready["checks"]["memory_auth"] == "ok", ready
            company_a = s1.post(
                f"{V1}/companies",
                headers=as_headers(user_a),
                json={
                    "name": f"Northwind Live {prefix}",
                    "industry": "retail software",
                    "country": "India",
                    "competitors": [{"name": "Rivalco", "relationship_type": "direct"}],
                },
            ).json()
            first = research(s1, company_a, user_a)
            memory = first["stats"]["memory"]
            assert memory["status"] == "retained" and memory["storage"] == "stored", memory
            assert first["stats"]["memory_prior"]["status"] == "empty"
            status = s1.get(
                f"{V1}/companies/{company_a['id']}/memory", headers=as_headers(user_a)
            ).json()
            assert status["provisioned"] is True

        # --- Session 2: a new app instance and SDK client read the earlier research. ----
        with session(migrated_db["app_url"], prefix) as s2:
            second = research(s2, company_a, user_a)
            prior = second["stats"]["memory_prior"]
            assert prior["status"] == "used", prior
            assert any(mentions_fact(i["excerpt"]) for i in prior["items"]), prior
            assert all(i["provenance"] for i in prior["items"])

            hits = recall(s2, company_a, user_a, "What is Rivalco's Starter plan price?")
            assert hits.status_code == 200, hits.text
            found = [h for h in hits.json()["results"] if mentions_fact(h["text"])]
            assert found, hits.json()
            # Raw evidence, plus facts Hindsight consolidated from it (labelled as synthesis).
            provenance = {h["provenance"] for h in found}
            assert "unverified_research" in provenance, found
            assert provenance <= {"unverified_research", "memory_synthesis"}, found

            # --- Isolation: user B (own company) cannot reach company A's memory. -------
            company_b = s2.post(
                f"{V1}/companies",
                headers=as_headers(user_b),
                json={"name": f"Contoso Live {prefix}", "industry": "retail software"},
            ).json()
            assert recall(s2, company_a, user_b, "Rivalco Starter plan").status_code == 404
            for path in ("memory", "memory/events", "research", "evidence"):
                r = s2.get(f"{V1}/companies/{company_a['id']}/{path}", headers=as_headers(user_b))
                assert r.status_code == 404, (path, r.status_code)
            own = recall(s2, company_b, user_b, "What is Rivalco's Starter plan price?")
            assert own.status_code == 200, own.text
            assert not any(mentions_fact(h["text"]) for h in own.json()["results"])
            # And at the Hindsight level: B's bank holds nothing of A's.
            bank_a = bank_id_for(prefix, uuid.UUID(company_a["id"]))
            bank_b = bank_id_for(prefix, uuid.UUID(company_b["id"]))
            assert bank_a != bank_b
            direct = await probe.recall(
                bank_b,
                "Rivalco Starter plan price",
                tags=None,
                max_tokens=1000,
                budget="low",
                types=None,
            )
            assert not any(mentions_fact(h.text) for h in direct)

            # Credentials never appear in what the API returns.
            for body in (hits.text, own.text, s2.get("/health/ready").text):
                assert "hsk_" not in body and KEY not in body

            # --- Cleanup through the API: deleting a company deletes its bank. ---------
            for company, owner in ((company_a, user_a), (company_b, user_b)):
                r = s2.delete(f"{V1}/companies/{company['id']}", headers=as_headers(owner))
                assert r.status_code == 204, r.text
        left = await probe._client.banks.list_banks(q=prefix, limit=100)
        assert [b.bank_id for b in left.banks] == []
    finally:
        try:  # never leave test banks behind, even if an assertion failed
            left = await probe._client.banks.list_banks(q=prefix, limit=100)
            for bank in left.banks:
                await probe.delete_bank(bank.bank_id)
        finally:
            await probe.close()
