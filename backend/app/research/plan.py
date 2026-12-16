"""Research planning: which questions to ask about which company.

Categories depend on the competitor relationship (a platform/ecosystem
competitor is not researched on product pricing the same way as a direct
rival) and on the industry. Everything here is configuration, not hardcoded to
one industry; the request can override the categories.
"""

from __future__ import annotations

import enum
import uuid
from dataclasses import dataclass
from typing import Literal

from app.db.models import CompetitorRelationship


class ResearchCategory(enum.StrEnum):
    PRODUCTS_SERVICES = "products_services"
    PRICING = "pricing"
    CUSTOMER_REVIEWS = "customer_reviews"
    NEWS = "news"
    MARKETING_POSITIONING = "marketing_positioning"
    PARTNERSHIPS = "partnerships"
    FINANCIALS = "financials"
    DELIVERY_OPERATIONS = "delivery_operations"
    DIGITAL_EXPERIENCE = "digital_experience"
    SECURITY_COMPLIANCE = "security_compliance"


@dataclass(frozen=True, slots=True)
class CategorySpec:
    query: str  # "{name}" is replaced with the quoted company name
    news: bool = False
    time_range: Literal["day", "week", "month", "year"] | None = None
    add_market: bool = False  # append the geographic market, where known


CATEGORY_SPECS: dict[ResearchCategory, CategorySpec] = {
    ResearchCategory.PRODUCTS_SERVICES: CategorySpec("{name} products services features"),
    ResearchCategory.PRICING: CategorySpec("{name} pricing plans fees", add_market=True),
    ResearchCategory.CUSTOMER_REVIEWS: CategorySpec(
        "{name} customer reviews complaints", add_market=True
    ),
    ResearchCategory.NEWS: CategorySpec("{name}", news=True, time_range="month"),
    ResearchCategory.MARKETING_POSITIONING: CategorySpec(
        "{name} brand positioning marketing campaign"
    ),
    ResearchCategory.PARTNERSHIPS: CategorySpec(
        "{name} partnership integration announcement", time_range="year"
    ),
    ResearchCategory.FINANCIALS: CategorySpec(
        "{name} annual report revenue financial results", time_range="year"
    ),
    ResearchCategory.DELIVERY_OPERATIONS: CategorySpec(
        "{name} delivery shipping returns policy", add_market=True
    ),
    ResearchCategory.DIGITAL_EXPERIENCE: CategorySpec("{name} app website user experience"),
    ResearchCategory.SECURITY_COMPLIANCE: CategorySpec("{name} security compliance certification"),
}

_C = ResearchCategory
BASE_CATEGORIES: dict[CompetitorRelationship, list[ResearchCategory]] = {
    CompetitorRelationship.DIRECT: [
        _C.PRODUCTS_SERVICES,
        _C.PRICING,
        _C.CUSTOMER_REVIEWS,
        _C.NEWS,
        _C.MARKETING_POSITIONING,
    ],
    CompetitorRelationship.INDIRECT: [
        _C.PRODUCTS_SERVICES,
        _C.PRICING,
        _C.CUSTOMER_REVIEWS,
        _C.NEWS,
    ],
    CompetitorRelationship.SUBSTITUTE: [_C.PRODUCTS_SERVICES, _C.PRICING, _C.CUSTOMER_REVIEWS],
    CompetitorRelationship.MARKET_LEADER: [
        _C.PRODUCTS_SERVICES,
        _C.CUSTOMER_REVIEWS,
        _C.NEWS,
        _C.MARKETING_POSITIONING,
        _C.FINANCIALS,
    ],
    CompetitorRelationship.ASPIRATIONAL_BENCHMARK: [
        _C.PRODUCTS_SERVICES,
        _C.MARKETING_POSITIONING,
        _C.CUSTOMER_REVIEWS,
        _C.NEWS,
    ],
    CompetitorRelationship.PLATFORM_ECOSYSTEM: [
        _C.PRODUCTS_SERVICES,
        _C.PARTNERSHIPS,
        _C.NEWS,
        _C.PRICING,
    ],
}
# The business itself: how the public sees it.
OWN_COMPANY_CATEGORIES = [_C.CUSTOMER_REVIEWS, _C.NEWS, _C.MARKETING_POSITIONING]

# Industry keyword → extra categories for direct-ish competitors.
INDUSTRY_CATEGORIES: list[tuple[tuple[str, ...], list[ResearchCategory]]] = [
    (
        ("commerce", "retail", "marketplace", "d2c", "logistic", "delivery", "shipping"),
        [_C.DELIVERY_OPERATIONS, _C.DIGITAL_EXPERIENCE],
    ),
    (
        ("saas", "software", "cloud", "platform", "technology", "tech"),
        [_C.DIGITAL_EXPERIENCE, _C.SECURITY_COMPLIANCE, _C.PARTNERSHIPS],
    ),
    (
        ("bank", "financ", "fintech", "insurance", "payment", "lending"),
        [_C.SECURITY_COMPLIANCE, _C.DIGITAL_EXPERIENCE],
    ),
    (("health", "medical", "pharma", "clinic"), [_C.SECURITY_COMPLIANCE]),
]
_INDUSTRY_SENSITIVE = {
    CompetitorRelationship.DIRECT,
    CompetitorRelationship.INDIRECT,
    CompetitorRelationship.MARKET_LEADER,
}


def categories_for(
    relationship: CompetitorRelationship | None, industry: str
) -> list[ResearchCategory]:
    if relationship is None:
        return list(OWN_COMPANY_CATEGORIES)
    cats = list(BASE_CATEGORIES[relationship])
    if relationship in _INDUSTRY_SENSITIVE:
        lowered = industry.lower()
        for keywords, extra in INDUSTRY_CATEGORIES:
            if any(k in lowered for k in keywords):
                cats.extend(c for c in extra if c not in cats)
    return cats


@dataclass(frozen=True, slots=True)
class ResearchSubject:
    competitor_id: uuid.UUID | None  # None = the company itself
    name: str
    website: str | None
    relationship: CompetitorRelationship | None
    market: str | None


@dataclass(frozen=True, slots=True)
class SearchTask:
    subject: ResearchSubject
    category: ResearchCategory
    query: str
    news: bool
    time_range: Literal["day", "week", "month", "year"] | None


def build_query(subject: ResearchSubject, spec: CategorySpec) -> str:
    name = '"' + subject.name.replace('"', "") + '"'
    query = spec.query.replace("{name}", name)
    if spec.add_market and subject.market:
        query = f"{query} {subject.market}"
    return query[:400]


def plan_search_tasks(
    subjects: list[ResearchSubject],
    industry: str,
    override: list[ResearchCategory] | None = None,
) -> list[SearchTask]:
    tasks: list[SearchTask] = []
    for subject in subjects:
        cats = override or categories_for(subject.relationship, industry)
        for category in cats:
            spec = CATEGORY_SPECS[category]
            tasks.append(
                SearchTask(
                    subject=subject,
                    category=category,
                    query=build_query(subject, spec),
                    news=spec.news,
                    time_range=spec.time_range,
                )
            )
    return tasks
