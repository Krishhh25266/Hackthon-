"""Research building blocks without a database or network."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest
from firecrawl.v2.types import Document, DocumentMetadata
from firecrawl.v2.utils.error_handler import (
    FirecrawlError,
    RateLimitError,
    RequestTimeoutError,
    UnauthorizedError,
    WebsiteNotSupportedError,
)
from tavily import errors as tavily_errors

from app.db.models import CompetitorRelationship as R
from app.integrations.firecrawl_client import FirecrawlExtractionProvider
from app.integrations.research.types import ResearchProviderError
from app.integrations.tavily_client import TavilySearchProvider
from app.research.dates import parse_publication_date
from app.research.plan import ResearchCategory as C
from app.research.plan import ResearchSubject, categories_for, plan_search_tasks
from app.research.scoring import classify_source, confidence
from app.research.url_safety import is_public_http_url
from tests.conftest import make_settings

# --- Planning ------------------------------------------------------------------------------


def test_categories_depend_on_relationship() -> None:
    platform = categories_for(R.PLATFORM_ECOSYSTEM, "e-commerce")
    assert C.PARTNERSHIPS in platform and C.DELIVERY_OPERATIONS not in platform
    leader = categories_for(R.MARKET_LEADER, "e-commerce")
    assert C.FINANCIALS in leader and C.DELIVERY_OPERATIONS in leader
    assert categories_for(None, "saas") == [C.CUSTOMER_REVIEWS, C.NEWS, C.MARKETING_POSITIONING]


def test_categories_depend_on_industry() -> None:
    assert C.SECURITY_COMPLIANCE in categories_for(R.DIRECT, "Banking & Financial Services")
    assert C.DELIVERY_OPERATIONS not in categories_for(R.DIRECT, "Banking")
    assert C.DIGITAL_EXPERIENCE in categories_for(R.DIRECT, "B2B SaaS")


def test_plan_builds_quoted_queries_with_market() -> None:
    subj = ResearchSubject(None, 'Acme "Co"', None, R.DIRECT, "India")
    tasks = plan_search_tasks([subj], "retail", override=[C.PRICING, C.NEWS])
    assert [t.category for t in tasks] == [C.PRICING, C.NEWS]
    assert tasks[0].query == '"Acme Co" pricing plans fees India'
    assert tasks[1].news is True and tasks[1].time_range == "month"


# --- Scoring & safety -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://www.amazon.com/prime", "official_website"),
        ("https://aws.amazon.com/", "official_website"),
        ("https://notamazon.com/", "web"),
        ("https://www.trustpilot.com/review/amazon.com", "review_platform"),
        ("https://play.google.com/store/apps/details?id=x", "app_store"),
        ("https://www.sec.gov/filing", "government"),
        ("https://rbi.org.in/x", "web"),
    ],
)
def test_classify_source(url: str, expected: str) -> None:
    assert classify_source(url, official_domain="amazon.com", news=False, mock=False) == expected


def test_confidence_heuristic() -> None:
    assert confidence("government", 1.0) == 0.85
    assert confidence("web", 0.0) == 0.2
    assert confidence("web", None) == 0.3
    assert confidence("mock", 1.0) == 0.0
    assert confidence("unknown-type", 1.0) == 0.4
    assert confidence("news", 7.0) == 0.6  # clamped


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("https://example.com/a", True),
        ("http://127.0.0.1/", False),
        ("http://169.254.169.254/latest/meta-data", False),
        ("http://192.168.1.1", False),
        ("http://[::1]/", False),
        ("http://localhost/", False),
        ("http://service.internal/", False),
        ("file:///etc/passwd", False),
        ("https://a:b@example.com/", False),
        ("https://example.com:2375/", False),
    ],
)
def test_url_safety(url: str, ok: bool) -> None:
    assert is_public_http_url(url) is ok


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026-11-02", date(2026, 11, 2)),
        ("2026-11-02T10:00:00Z", date(2026, 11, 2)),
        ("Mon, 02 Nov 2026 10:00:00 GMT", date(2026, 11, 2)),
        ("last tuesday", None),
        (None, None),
    ],
)
def test_parse_publication_date(raw: Any, expected: date | None) -> None:
    assert parse_publication_date(raw) == expected


# --- Provider adapters (SDK clients stubbed, no network) -----------------------------------


async def test_tavily_maps_results(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = TavilySearchProvider("tvly-test")
    calls: dict[str, Any] = {}

    async def fake_search(query: str, **kwargs: Any) -> dict[str, Any]:
        calls.update(kwargs, query=query)
        return {
            "results": [
                {
                    "url": "https://news.example/a",
                    "title": "A",
                    "content": "Snippet",
                    "score": 0.8,
                    "published_date": "Mon, 02 Nov 2026 10:00:00 GMT",
                },
                {"title": "no url"},
            ]
        }

    monkeypatch.setattr(provider._client, "search", fake_search)
    hits = await provider.search('"Acme" news', max_results=3, news=True, time_range="month")
    assert calls["topic"] == "news" and calls["max_results"] == 3
    assert calls["include_answer"] is False  # sources only, no provider-written summary
    assert len(hits) == 1
    assert hits[0].relevance == 0.8 and hits[0].publication_date == date(2026, 11, 2)


@pytest.mark.parametrize(
    ("exc", "retryable"),
    [
        (tavily_errors.UsageLimitExceededError("x"), True),
        (tavily_errors.InvalidAPIKeyError("x"), False),
        (tavily_errors.TimeoutError(30), True),
        (ConnectionError("down"), True),
    ],
)
async def test_tavily_error_mapping(
    monkeypatch: pytest.MonkeyPatch, exc: Exception, retryable: bool
) -> None:
    provider = TavilySearchProvider("tvly-test")

    async def boom(*a: Any, **k: Any) -> None:
        raise exc

    monkeypatch.setattr(provider._client, "search", boom)
    with pytest.raises(ResearchProviderError) as err:
        await provider.search("q", max_results=1)
    assert err.value.retryable is retryable
    assert err.value.provider == "tavily"


async def test_firecrawl_maps_document(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = FirecrawlExtractionProvider("fc-test", timeout_seconds=20)
    calls: dict[str, Any] = {}

    async def fake_scrape(url: str, **kwargs: Any) -> Document:
        calls.update(kwargs)
        return Document(
            markdown="# Acme\nWe sell things.",
            metadata=DocumentMetadata(
                title="Acme",
                description="Acme sells things",
                url="https://acme.example/",
                status_code=200,
                published_time="2026-10-01T00:00:00Z",
            ),
        )

    monkeypatch.setattr(provider._client, "scrape", fake_scrape)
    page = await provider.extract("https://acme.example")
    assert calls["formats"] == ["markdown"] and calls["timeout"] == 20000
    assert page.title == "Acme" and page.description == "Acme sells things"
    assert page.status_code == 200 and page.publication_date == date(2026, 10, 1)


@pytest.mark.parametrize(
    ("exc", "retryable"),
    [
        (RateLimitError("slow down", 429), True),
        (UnauthorizedError("bad key", 401), False),
        (RequestTimeoutError("slow", 408), True),
        (WebsiteNotSupportedError("no", 403), False),
        (FirecrawlError("server", 502), True),
        (FirecrawlError("client", 400), False),
        (RuntimeError("socket closed sk-secret"), True),
    ],
)
async def test_firecrawl_error_mapping(
    monkeypatch: pytest.MonkeyPatch, exc: Exception, retryable: bool
) -> None:
    provider = FirecrawlExtractionProvider("fc-test")

    async def boom(*a: Any, **k: Any) -> None:
        raise exc

    monkeypatch.setattr(provider._client, "scrape", boom)
    with pytest.raises(ResearchProviderError) as err:
        await provider.extract("https://acme.example")
    assert err.value.retryable is retryable
    assert "secret" not in err.value.message and err.value.message.startswith("Firecrawl")


def test_mock_mode_refused_in_production() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="mock"):
        make_settings(
            app_env="production",
            research_provider_mode="mock",
            cors_allowed_origins="https://app.example.com",
        )


def test_build_providers_from_settings() -> None:
    from app.agents.research_agent import build_providers

    none = build_providers(make_settings())
    assert none.search is None and none.extraction is None and not none.mock
    live = build_providers(make_settings(tavily_api_key="t", firecrawl_api_key="f"))
    assert live.search.name == "tavily" and live.extraction.name == "firecrawl"  # type: ignore[union-attr]
    mock = build_providers(make_settings(research_provider_mode="mock"))
    assert mock.mock and mock.search.name == "mock"  # type: ignore[union-attr]


def test_aggregator_profiles_are_not_news() -> None:
    url = "https://tavily.com/knowledge/company/yIg9BumgrtmF"
    assert classify_source(url, official_domain=None, news=True, mock=False) == "data_aggregator"
    assert (
        classify_source(
            "https://www.crunchbase.com/organization/shopify",
            official_domain=None,
            news=False,
            mock=False,
        )
        == "data_aggregator"
    )
    assert confidence("data_aggregator", 1.0) == 0.45
