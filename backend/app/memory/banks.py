"""Bank naming and tagging: the identity half of memory isolation.

A company's bank ID is derived from the company's UUID (never from request input),
so code can only reach the bank of a company it has already authorized. Every
memory is additionally tagged with its company, so results are checked again on
the way out.
"""

from __future__ import annotations

import uuid

COMPANY_TAG_PREFIX = "company:"
KIND_TAG_PREFIX = "kind:"


def bank_id_for(prefix: str, company_id: uuid.UUID) -> str:
    return f"{prefix}-company-{company_id}"


def company_tag(company_id: uuid.UUID) -> str:
    return f"{COMPANY_TAG_PREFIX}{company_id}"


def kind_tag(kind: str) -> str:
    return f"{KIND_TAG_PREFIX}{kind}"


def kind_of(tags: list[str]) -> str | None:
    for t in tags:
        if t.startswith(KIND_TAG_PREFIX):
            return t[len(KIND_TAG_PREFIX) :]
    return None


def belongs_to_other_company(
    tags: list[str], metadata: dict[str, str], company_id: uuid.UUID
) -> bool:
    """True if a memory carries any marker of a *different* company. Memories without
    markers (e.g. server-made observations) are judged by their bank alone."""
    own = company_tag(company_id)
    if any(t.startswith(COMPANY_TAG_PREFIX) and t != own for t in tags):
        return True
    marked = metadata.get("company_id")
    return marked is not None and marked != str(company_id)
