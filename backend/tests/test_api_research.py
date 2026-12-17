"""Research workflow end to end: API → background agent → Postgres."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from fastapi.testclient import TestClient

from app.agents.research_agent import ResearchProviders
from app.api.deps import get_research_providers
from app.integrations.research.types import ExtractedPage, ResearchProviderError, SearchHit
from tests.conftest import as_headers, build_api_client, create_auth_user

pytestmark = pytest.mark.db
V1 = "/api/v1"


class FakeSearch:
    name = "tavily"

    def __init__(self, behaviour: Callable[[str], list[SearchHit]] | None = None) -> None:
        self.queries: list[str] = []
        self._behaviour = behaviour

    async def search(
        self, query: str, *, max_results: int, news: bool = False, time_range: Any = None
    ) -> list[SearchHit]:
        self.queries.append(query)
        if self._behaviour:
            return self._behaviour(query)
        slug = abs(hash(query)) % 10**8
        return [
            SearchHit(
                url=f"https://news{slug}.example/{i}",
                title=f"T{i} {query}",
                excerpt=f"Excerpt {i} for {query}",
                relevance=0.9,
                publication_date=None,
                provider="tavily",
            )
            for i in range(min(max_results, 2))
        ]


class FakeExtract:
    name = "firecrawl"

    def __init__(self, fail: bool = False) -> None:
        self.urls: list[str] = []
        self.fail = fail

    async def extract(self, url: str) -> ExtractedPage:
        self.urls.append(url)
        if self.fail:
            raise ResearchProviderError("Firecrawl extraction failed.", provider="firecrawl")
        return ExtractedPage(
            url=url,
            title="Home",
            description=f"Official site of {url}",
            markdown="# Home\nWe sell eco goods.",
            publication_date=None,
            status_code=200,
            provider="firecrawl",
        )


@pytest.fixture
def make_client(migrated_db: dict[str, str]) -> Iterator[Callable[..., TestClient]]:
    clients: list[TestClient] = []

    def factory(providers: ResearchProviders, **settings: Any) -> TestClient:
        client = build_api_client(migrated_db["app_url"], **settings)
        client.app.dependency_overrides[get_research_providers] = lambda: providers
        client.__enter__()
        clients.append(client)
        return client

    yield factory
    for c in clients:
        c.__exit__(None, None, None)


@pytest_asyncio.fixture
async def users(superuser: asyncpg.Connection) -> dict[str, uuid.UUID]:
    return {n: await create_auth_user(superuser) for n in ("owner", "viewer", "outsider")}


def onboard(
    client: TestClient, owner: uuid.UUID, viewer: uuid.UUID | None = None, **overrides: Any
) -> dict[str, Any]:
    body = {
        "name": "Northwind",
        "industry": "e-commerce",
        "country": "India",
        "website": "https://northwind.example",
        "competitors": [
            {
                "name": "Amazon",
                "website": "https://amazon.example",
                "relationship_type": "market_leader",
            },
            {"name": "Google", "relationship_type": "platform_ecosystem"},
        ],
        **overrides,
    }
    company = client.post(f"{V1}/companies", json=body, headers=as_headers(owner)).json()
    if viewer:
        client.post(
            f"{V1}/companies/{company['id']}/members",
            json={"user_id": str(viewer), "role": "viewer"},
            headers=as_headers(owner),
        )
    return company


def start(client: TestClient, company: dict, user: uuid.UUID, **body: Any):  # noqa: ANN201
    return client.post(
        f"{V1}/companies/{company['id']}/research", json=body, headers=as_headers(user)
    )


# --- Happy path ----------------------------------------------------------------------------


def test_research_run_collects_evidence_with_provenance(make_client, users) -> None:  # noqa: ANN001
    search, extract = FakeSearch(), FakeExtract()
    client = make_client(ResearchProviders(search, extract))
    company = onboard(client, users["owner"], users["viewer"])

    resp = start(client, company, users["owner"])
    assert resp.status_code == 202, resp.text
    run = resp.json()
    assert run["status"] == "queued"

    # TestClient runs background tasks before returning, so the run is finished.
    done = client.get(f"{V1}/research/{run['id']}", headers=as_headers(users["viewer"])).json()
    assert done["status"] == "completed", done
    stats = done["stats"]
    # own company (3 categories) + Amazon (market leader, e-commerce: 7) + Google (platform: 4)
    assert stats["searches_attempted"] == 14 == len(search.queries)
    assert stats["extractions_attempted"] == 2  # Northwind + Amazon have websites; Google doesn't
    assert sorted(extract.urls) == ["https://amazon.example/", "https://northwind.example/"]
    assert stats["evidence_saved"] == 14 * 2 + 2
    assert stats["mock_data"] is False
    assert done["started_at"] and done["completed_at"]

    ev = client.get(
        f"{V1}/companies/{company['id']}/evidence?limit=100", headers=as_headers(users["viewer"])
    ).json()
    assert ev["total"] == 30
    item = next(e for e in ev["items"] if e["category"] == "financials")
    assert item["source_url"].startswith("https://news")
    assert item["verification_status"] == "unverified"
    assert item["research_run_id"] == run["id"]
    assert item["source_document_id"] is not None
    assert item["metadata"]["query"] == '"Amazon" annual report revenue financial results'
    assert item["geographic_context"] == "India"
    assert float(item["confidence"]) == pytest.approx(0.38)  # web 0.4 × (0.5 + 0.5×0.9)

    site = next(e for e in ev["items"] if e["category"] == "website" and e["competitor_id"])
    assert site["source_type"] == "official_website"
    assert site["metadata"]["self_reported"] is True

    own = client.get(
        f"{V1}/companies/{company['id']}/evidence?own_company=true&limit=100",
        headers=as_headers(users["viewer"]),
    ).json()
    assert own["total"] == 3 * 2 + 1
    assert all(e["competitor_id"] is None for e in own["items"])


async def test_source_documents_are_stored(make_client, users, superuser) -> None:  # noqa: ANN001
    client = make_client(ResearchProviders(FakeSearch(), FakeExtract()))
    company = onboard(client, users["owner"])
    run = start(client, company, users["owner"]).json()
    rows = await superuser.fetch(
        "select provider, retrieval_method, content, content_sha256 from source_documents "
        "where research_run_id = $1",
        uuid.UUID(run["id"]),
    )
    assert {r["retrieval_method"] for r in rows} == {"search", "extraction"}
    page = next(r for r in rows if r["retrieval_method"] == "extraction")
    assert page["content"].startswith("# Home") and len(page["content_sha256"]) == 64


def test_category_override_and_subset(make_client, users) -> None:  # noqa: ANN001
    search = FakeSearch()
    client = make_client(ResearchProviders(search, FakeExtract()))
    company = onboard(client, users["owner"])
    amazon = company["competitor_ids"][0]
    run = start(
        client,
        company,
        users["owner"],
        competitor_ids=[amazon],
        categories=["pricing"],
        include_own_company=False,
        include_website_extraction=False,
        max_results_per_query=1,
    ).json()
    assert search.queries == ['"Amazon" pricing plans fees India']
    done = client.get(f"{V1}/research/{run['id']}", headers=as_headers(users["owner"])).json()
    assert done["stats"]["evidence_saved"] == 1


# --- Failures are recorded, never papered over ---------------------------------------------


def test_partial_failure(make_client, users) -> None:  # noqa: ANN001
    def flaky(query: str) -> list[SearchHit]:
        if "pricing" in query:
            raise ResearchProviderError(
                "Tavily usage limit reached.", provider="tavily", retryable=True
            )
        return []  # nothing found: store nothing

    client = make_client(ResearchProviders(FakeSearch(flaky), FakeExtract(fail=True)))
    company = onboard(client, users["owner"])
    run = start(client, company, users["owner"]).json()
    done = client.get(f"{V1}/research/{run['id']}", headers=as_headers(users["owner"])).json()
    assert done["status"] == "partially_completed"
    s = done["stats"]
    assert s["searches_failed"] == 1 and s["extractions_failed"] == 2
    assert s["searches_empty"] == s["searches_succeeded"] == 13
    assert s["evidence_saved"] == 0
    assert {e["provider"] for e in s["errors"]} == {"tavily", "firecrawl"}


def test_total_failure(make_client, users) -> None:  # noqa: ANN001
    def down(query: str) -> list[SearchHit]:
        raise ResearchProviderError("Tavily search failed.", provider="tavily", retryable=True)

    client = make_client(ResearchProviders(FakeSearch(down), None))
    company = onboard(client, users["owner"])
    run = start(client, company, users["owner"], include_website_extraction=False).json()
    done = client.get(f"{V1}/research/{run['id']}", headers=as_headers(users["owner"])).json()
    assert done["status"] == "failed"
    assert "All research requests failed" in done["error_message"]


def test_unsafe_and_duplicate_results_skipped(make_client, users) -> None:  # noqa: ANN001
    def results(query: str) -> list[SearchHit]:
        def mk(u: str) -> SearchHit:
            return SearchHit(
                url=u,
                title="t",
                excerpt="e",
                relevance=0.5,
                publication_date=None,
                provider="tavily",
            )

        return [
            mk("http://169.254.169.254/latest"),
            mk("https://same.example/x"),
            mk("https://same.example/x"),
        ]

    client = make_client(ResearchProviders(FakeSearch(results), FakeExtract()))
    company = onboard(client, users["owner"], website="http://10.0.0.7/")
    amazon = company["competitor_ids"][0]
    run = start(
        client, company, users["owner"], competitor_ids=[amazon], categories=["news"]
    ).json()
    s = client.get(f"{V1}/research/{run['id']}", headers=as_headers(users["owner"])).json()["stats"]
    # 2 searches (own + Amazon): each returns 1 unsafe + 1 dup; plus own unsafe website.
    assert s["unsafe_urls_skipped"] == 3
    assert s["duplicates_skipped"] == 2
    assert s["evidence_saved"] == 2 + 1  # one per subject + Amazon's website


def test_crash_marks_run_failed(make_client, users) -> None:  # noqa: ANN001
    def explode(query: str) -> list[SearchHit]:
        raise RuntimeError("unexpected bug with secret token abc123")

    client = make_client(ResearchProviders(FakeSearch(explode), None))
    company = onboard(client, users["owner"])
    run = start(client, company, users["owner"], include_website_extraction=False).json()
    done = client.get(f"{V1}/research/{run['id']}", headers=as_headers(users["owner"])).json()
    assert done["status"] == "failed"
    assert done["error_message"] == "Research failed due to an internal error."
    assert "abc123" not in str(done)


# --- Guards --------------------------------------------------------------------------------


def test_requires_configured_providers(make_client, users) -> None:  # noqa: ANN001
    client = make_client(ResearchProviders(None, None))
    company = onboard(client, users["owner"])
    r = start(client, company, users["owner"])
    assert r.status_code == 503 and r.json()["error"]["details"] == {"integration": "tavily"}

    client2 = make_client(ResearchProviders(FakeSearch(), None))
    r2 = start(client2, company, users["owner"])
    assert r2.status_code == 503 and r2.json()["error"]["details"] == {"integration": "firecrawl"}
    assert (
        start(client2, company, users["owner"], include_website_extraction=False).status_code == 202
    )


async def test_one_active_run_per_company(make_client, users, superuser) -> None:  # noqa: ANN001
    client = make_client(ResearchProviders(FakeSearch(), FakeExtract()))
    company = onboard(client, users["owner"])
    await superuser.execute(
        "insert into research_runs (company_id, status) values ($1, 'running')",
        uuid.UUID(company["id"]),
    )
    r = start(client, company, users["owner"])
    assert r.status_code == 409
    assert "already in progress" in r.json()["error"]["message"]


async def test_stale_run_is_recovered(make_client, users, superuser) -> None:  # noqa: ANN001
    client = make_client(ResearchProviders(FakeSearch(), FakeExtract()))
    company = onboard(client, users["owner"])
    stale = await superuser.fetchval(
        "insert into research_runs (company_id, status, created_at) "
        "values ($1, 'running', now() - interval '2 hours') returning id",
        uuid.UUID(company["id"]),
    )
    assert start(client, company, users["owner"]).status_code == 202
    old = client.get(f"{V1}/research/{stale}", headers=as_headers(users["owner"])).json()
    assert old["status"] == "failed" and "Interrupted" in old["error_message"]


def test_daily_cap(make_client, users) -> None:  # noqa: ANN001
    client = make_client(ResearchProviders(FakeSearch(), None), research_max_runs_per_day=2)
    company = onboard(client, users["owner"])
    kw = {"include_website_extraction": False, "categories": ["news"]}
    assert start(client, company, users["owner"], **kw).status_code == 202
    assert start(client, company, users["owner"], **kw).status_code == 202
    r = start(client, company, users["owner"], **kw)
    assert r.status_code == 429 and r.json()["error"]["code"] == "rate_limited"


def test_validation_and_authorization(make_client, users) -> None:  # noqa: ANN001
    client = make_client(ResearchProviders(FakeSearch(), FakeExtract()))
    company = onboard(client, users["owner"], users["viewer"])
    other = onboard(client, users["outsider"])
    foreign = other["competitor_ids"][0]

    r = start(client, company, users["owner"], competitor_ids=[foreign])
    assert r.status_code == 422 and r.json()["error"]["details"]["competitor_ids"] == [foreign]
    assert start(client, company, users["owner"], categories=["gossip"]).status_code == 422
    assert start(client, company, users["owner"], max_results_per_query=50).status_code == 422
    assert (
        start(
            client, company, users["owner"], competitor_ids=[], include_own_company=False
        ).status_code
        == 422
    )
    assert start(client, company, users["viewer"]).status_code == 403
    assert start(client, company, users["outsider"]).status_code == 404

    run = start(client, company, users["owner"]).json()
    h_out = as_headers(users["outsider"])
    assert client.get(f"{V1}/research/{run['id']}", headers=h_out).status_code == 404
    assert client.get(f"{V1}/companies/{company['id']}/evidence", headers=h_out).status_code == 404
    assert client.get(f"{V1}/companies/{other['id']}/evidence", headers=h_out).json()["total"] == 0
    runs = client.get(
        f"{V1}/companies/{company['id']}/research", headers=as_headers(users["viewer"])
    ).json()
    assert runs["total"] == 1


def test_mock_mode_is_labelled(make_client, users) -> None:  # noqa: ANN001
    from app.agents.research_agent import build_providers
    from tests.conftest import make_settings

    client = make_client(build_providers(make_settings(research_provider_mode="mock")))
    company = onboard(client, users["owner"])
    run = start(client, company, users["owner"], categories=["news"]).json()
    assert run["research_scope"]["provider_mode"] == "mock"
    done = client.get(f"{V1}/research/{run['id']}", headers=as_headers(users["owner"])).json()
    assert done["stats"]["mock_data"] is True
    ev = client.get(
        f"{V1}/companies/{company['id']}/evidence?limit=100", headers=as_headers(users["owner"])
    ).json()["items"]
    assert ev and all(e["source_type"] == "mock" and float(e["confidence"]) == 0 for e in ev)
    assert all(
        "MOCK DATA" in e["claim"] and ".invalid/" in e["source_url"]
        for e in ev
        if e["category"] != "website"
    )
    assert all(e["metadata"]["mock"] is True for e in ev)
    assert (
        client.get(
            f"{V1}/companies/{company['id']}/evidence?min_confidence=0.1",
            headers=as_headers(users["owner"]),
        ).json()["total"]
        == 0
    )
