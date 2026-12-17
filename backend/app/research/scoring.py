"""Source classification and evidence confidence.

Confidence (0–1) is a transparent heuristic, not a measured accuracy:

    confidence = SOURCE_WEIGHT[source_type] × (0.5 + 0.5 × relevance)

* source weight reflects how much a source type is usually trusted for factual
  claims: a regulator outranks a company's own (self-promotional) site, which
  outranks an arbitrary web page;
* relevance is the provider's score (missing → 0.5; direct extraction → 1).

Everything collected here starts as ``unverified``. Mock data gets 0.
"""

from __future__ import annotations

from app.research.url_safety import hostname

SOURCE_WEIGHTS: dict[str, float] = {
    "government": 0.85,
    "official_website": 0.65,
    "news": 0.6,
    "app_store": 0.55,
    "review_platform": 0.5,
    # Company-profile pages compiled by data providers: second-hand summaries.
    "data_aggregator": 0.45,
    "web": 0.4,
    "mock": 0.0,
}

DATA_AGGREGATOR_DOMAINS = (
    "tavily.com",  # Tavily's /knowledge company profiles appear in its own results
    "crunchbase.com",
    "zoominfo.com",
    "pitchbook.com",
    "cbinsights.com",
    "craft.co",
    "owler.com",
)

REVIEW_DOMAINS = (
    "trustpilot.com",
    "g2.com",
    "capterra.com",
    "glassdoor.com",
    "yelp.com",
    "sitejabber.com",
    "reviews.io",
    "trustradius.com",
    "getapp.com",
    "mouthshut.com",
)
APP_STORE_DOMAINS = ("apps.apple.com", "play.google.com")
GOVERNMENT_SUFFIXES = (".gov", ".gov.in", ".gov.uk", ".gov.au", ".gc.ca", ".europa.eu", ".gob.mx")


def _matches(host: str, domains: tuple[str, ...]) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


def classify_source(url: str, *, official_domain: str | None, news: bool, mock: bool) -> str:
    if mock:
        return "mock"
    host = hostname(url) or ""
    if official_domain and (host == official_domain or host.endswith("." + official_domain)):
        return "official_website"
    if host.endswith(GOVERNMENT_SUFFIXES) or _matches(host, ("gov",)):
        return "government"
    if _matches(host, APP_STORE_DOMAINS):
        return "app_store"
    if _matches(host, REVIEW_DOMAINS):
        return "review_platform"
    if _matches(host, DATA_AGGREGATOR_DOMAINS):
        return "data_aggregator"  # checked before `news`: a profile page is not news
    if news:
        return "news"
    return "web"


def confidence(source_type: str, relevance: float | None) -> float:
    weight = SOURCE_WEIGHTS.get(source_type, SOURCE_WEIGHTS["web"])
    rel = 0.5 if relevance is None else min(max(relevance, 0.0), 1.0)
    return round(weight * (0.5 + 0.5 * rel), 3)
