"""Provider-neutral research types. Tavily, Firecrawl (and the dev-only mock)
implement these protocols, so providers can be swapped without touching the
research workflow."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal, Protocol

from app.core.exceptions import ExternalServiceError

ProviderName = Literal["tavily", "firecrawl", "mock"]


@dataclass(frozen=True, slots=True)
class SearchHit:
    url: str
    title: str | None
    excerpt: str | None
    relevance: float | None  # provider score, 0–1 when given
    publication_date: date | None
    provider: ProviderName
    raw: dict[str, Any] = field(default_factory=dict, repr=False)


@dataclass(frozen=True, slots=True)
class ExtractedPage:
    url: str  # final URL after redirects, when the provider reports it
    title: str | None
    description: str | None
    markdown: str | None
    publication_date: date | None
    status_code: int | None
    provider: ProviderName
    metadata: dict[str, Any] = field(default_factory=dict, repr=False)


class ResearchProviderError(ExternalServiceError):
    """A provider call failed. ``retryable`` marks rate limits and timeouts."""

    def __init__(self, message: str, *, provider: str, retryable: bool = False) -> None:
        super().__init__(message, details={"provider": provider})
        self.provider = provider
        self.retryable = retryable


class SearchProvider(Protocol):
    name: ProviderName

    async def search(
        self,
        query: str,
        *,
        max_results: int,
        news: bool = False,
        time_range: Literal["day", "week", "month", "year"] | None = None,
    ) -> list[SearchHit]: ...


class ExtractionProvider(Protocol):
    name: ProviderName

    async def extract(self, url: str) -> ExtractedPage: ...
