"""Tavily web search (tavily-python AsyncTavilyClient.search)."""

from __future__ import annotations

from typing import Any, Literal

import structlog
from tavily import AsyncTavilyClient
from tavily import errors as tavily_errors

from app.integrations.research.types import ResearchProviderError, SearchHit
from app.research.dates import parse_publication_date

logger = structlog.get_logger(__name__)


class TavilySearchProvider:
    name: Literal["tavily"] = "tavily"

    def __init__(self, api_key: str, *, timeout_seconds: float = 30) -> None:
        self._client = AsyncTavilyClient(api_key=api_key)
        self._timeout = timeout_seconds

    async def search(
        self,
        query: str,
        *,
        max_results: int,
        news: bool = False,
        time_range: Literal["day", "week", "month", "year"] | None = None,
    ) -> list[SearchHit]:
        try:
            response: dict[str, Any] = await self._client.search(
                query,
                search_depth="basic",
                topic="news" if news else "general",
                time_range=time_range,
                max_results=max_results,
                include_answer=False,  # we keep sources, not a provider-written summary
                include_raw_content=False,
                timeout=self._timeout,
            )
        except tavily_errors.UsageLimitExceededError as exc:
            raise ResearchProviderError(
                "Tavily usage limit reached.", provider=self.name, retryable=True
            ) from exc
        except tavily_errors.TimeoutError as exc:
            raise ResearchProviderError(
                "Tavily search timed out.", provider=self.name, retryable=True
            ) from exc
        except (tavily_errors.InvalidAPIKeyError, tavily_errors.MissingAPIKeyError) as exc:
            raise ResearchProviderError("Tavily rejected the API key.", provider=self.name) from exc
        except (tavily_errors.ForbiddenError, tavily_errors.BadRequestError) as exc:
            raise ResearchProviderError(
                "Tavily refused the search request.", provider=self.name
            ) from exc
        except Exception as exc:  # network errors, unexpected HTTP status
            logger.warning("tavily_search_failed", error_type=type(exc).__name__)
            raise ResearchProviderError(
                "Tavily search failed.", provider=self.name, retryable=True
            ) from exc

        hits: list[SearchHit] = []
        for item in response.get("results") or []:
            url = item.get("url")
            if not isinstance(url, str) or not url:
                continue
            score = item.get("score")
            hits.append(
                SearchHit(
                    url=url,
                    title=item.get("title") or None,
                    excerpt=item.get("content") or None,
                    relevance=float(score) if isinstance(score, int | float) else None,
                    publication_date=parse_publication_date(item.get("published_date")),
                    provider=self.name,
                    raw={k: item.get(k) for k in ("score", "published_date") if k in item},
                )
            )
        return hits
