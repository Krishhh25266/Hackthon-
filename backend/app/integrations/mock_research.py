"""Development-only mock providers. Every result is labelled as mock data in its
text, its URL (example.invalid, a reserved non-resolvable domain) and its
provider name, and mock evidence is stored with confidence 0. Production
settings refuse mock mode."""

from __future__ import annotations

import hashlib
from typing import Literal

from app.integrations.research.types import ExtractedPage, SearchHit

MOCK_NOTICE = "[MOCK DATA — not real research]"


class MockSearchProvider:
    name: Literal["mock"] = "mock"

    async def search(
        self,
        query: str,
        *,
        max_results: int,
        news: bool = False,
        time_range: Literal["day", "week", "month", "year"] | None = None,
    ) -> list[SearchHit]:
        slug = hashlib.sha256(query.encode()).hexdigest()[:10]
        return [
            SearchHit(
                url=f"https://example.invalid/mock/{slug}/{i}",
                title=f"{MOCK_NOTICE} Result {i + 1} for: {query}",
                excerpt=f"{MOCK_NOTICE} Placeholder text for the query '{query}'.",
                relevance=0.0,
                publication_date=None,
                provider=self.name,
            )
            for i in range(min(max_results, 2))
        ]


class MockExtractionProvider:
    name: Literal["mock"] = "mock"

    async def extract(self, url: str) -> ExtractedPage:
        return ExtractedPage(
            url=url,
            title=f"{MOCK_NOTICE} {url}",
            description=None,
            markdown=f"{MOCK_NOTICE} No page was fetched for {url}.",
            publication_date=None,
            status_code=None,
            provider=self.name,
        )
