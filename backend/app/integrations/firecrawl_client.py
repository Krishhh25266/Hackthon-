"""Firecrawl page extraction (firecrawl-py v2 AsyncFirecrawl.scrape)."""

from __future__ import annotations

from typing import Any, Literal

import structlog
from firecrawl import AsyncFirecrawl
from firecrawl.v2.utils.error_handler import (
    FirecrawlError,
    RateLimitError,
    RequestTimeoutError,
    UnauthorizedError,
    WebsiteNotSupportedError,
)

from app.integrations.research.types import ExtractedPage, ResearchProviderError
from app.research.dates import parse_publication_date

logger = structlog.get_logger(__name__)


class FirecrawlExtractionProvider:
    name: Literal["firecrawl"] = "firecrawl"

    def __init__(self, api_key: str, *, timeout_seconds: int = 30) -> None:
        self._client = AsyncFirecrawl(api_key=api_key, max_retries=2)
        self._timeout_ms = timeout_seconds * 1000

    async def extract(self, url: str) -> ExtractedPage:
        try:
            doc = await self._client.scrape(
                url,
                formats=["markdown"],
                only_main_content=True,
                block_ads=True,
                timeout=self._timeout_ms,
            )
        except RateLimitError as exc:
            raise ResearchProviderError(
                "Firecrawl rate limit reached.", provider=self.name, retryable=True
            ) from exc
        except RequestTimeoutError as exc:
            raise ResearchProviderError(
                "Firecrawl extraction timed out.", provider=self.name, retryable=True
            ) from exc
        except UnauthorizedError as exc:
            raise ResearchProviderError(
                "Firecrawl rejected the API key.", provider=self.name
            ) from exc
        except WebsiteNotSupportedError as exc:
            raise ResearchProviderError(
                "Firecrawl does not support this website.", provider=self.name
            ) from exc
        except FirecrawlError as exc:
            raise ResearchProviderError(
                "Firecrawl extraction failed.",
                provider=self.name,
                retryable=(exc.status_code or 500) >= 500,
            ) from exc
        except Exception as exc:
            logger.warning("firecrawl_extract_failed", error_type=type(exc).__name__)
            raise ResearchProviderError(
                "Firecrawl extraction failed.", provider=self.name, retryable=True
            ) from exc

        meta = doc.metadata
        meta_dict: dict[str, Any] = meta.model_dump(exclude_none=True) if meta else {}
        return ExtractedPage(
            url=(meta.url or meta.source_url or url) if meta else url,
            title=(meta.title or meta.og_title) if meta else None,
            description=(meta.description or meta.og_description) if meta else None,
            markdown=doc.markdown,
            publication_date=parse_publication_date(meta.published_time if meta else None),
            status_code=meta.status_code if meta else None,
            provider=self.name,
            metadata={
                k: meta_dict[k]
                for k in ("language", "status_code", "content_type", "cache_state")
                if k in meta_dict
            },
        )
