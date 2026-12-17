"""Access matrix over EVERY route in the OpenAPI document, so a new endpoint that forgets
authentication, tenant scoping or a role check fails here without anyone having to
remember to add a test for it.

* no token / a forged token          → 401 on every non-health route
* a member of another company        → 404 on every route that names this company's data
                                       (never 403: that would confirm the record exists)
* a viewer of this company           → 403 on every write that needs analyst or above
After the hostile requests, the seeded data is checked to be unchanged.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from app.agents.research_agent import ResearchProviders
from app.api.deps import get_llm_provider, get_research_providers
from tests.auth_helpers import auth_header, make_token
from tests.conftest import as_headers, build_api_client, create_auth_user
from tests.test_api_intelligence import FakeLLM
from tests.test_api_research import FakeExtract, FakeSearch

pytestmark = pytest.mark.db
TODAY = datetime.now(UTC).date()
PUBLIC = {"/health", "/health/ready"}
# Routes that act on no existing tenant data (they create or list the caller's own).
CALLER_SCOPED = {("GET", "/api/v1/me"), ("POST", "/api/v1/companies"), ("GET", "/api/v1/companies")}
# Viewer-level operations that use POST because they take a body.
VIEWER_POSTS = {("POST", "/api/v1/companies/{company_id}/memory/recall")}


def _bodies(ids: dict[str, str]) -> dict[tuple[str, str], dict[str, Any]]:
    p = "/api/v1"
    return {
        ("POST", f"{p}/companies"): {"name": "New Co", "industry": "retail"},
        ("PATCH", f"{p}/companies/{{company_id}}"): {"name": "Hijacked"},
        ("POST", f"{p}/companies/{{company_id}}/members"): {
            "user_id": ids["spare_user"],
            "role": "admin",
        },
        ("PATCH", f"{p}/companies/{{company_id}}/members/{{user_id}}"): {"role": "viewer"},
        ("POST", f"{p}/companies/{{company_id}}/competitors"): {"name": "Planted"},
        ("PATCH", f"{p}/competitors/{{competitor_id}}"): {"name": "Renamed"},
        ("POST", f"{p}/companies/{{company_id}}/metrics"): {
            "metric_name": "Revenue",
            "metric_value": "1",
        },
        ("POST", f"{p}/companies/{{company_id}}/research"): {},
        ("POST", f"{p}/companies/{{company_id}}/memory/recall"): {"query": "pricing"},
        ("POST", f"{p}/companies/{{company_id}}/memory/reflect"): {"query": "pricing"},
        ("POST", f"{p}/companies/{{company_id}}/memory/notes"): {"text": "planted note"},
        ("POST", f"{p}/companies/{{company_id}}/analyses"): {},
        ("PATCH", f"{p}/recommendations/{{recommendation_id}}"): {"status": "accepted"},
        ("POST", f"{p}/recommendations/{{recommendation_id}}/actions"): {"title": "Planted"},
        ("PATCH", f"{p}/actions/{{action_id}}"): {"title": "Renamed"},
        ("POST", f"{p}/companies/{{company_id}}/outcomes"): {
            "metric_name": "m",
            "observed_value": "1",
            "period_start": str(TODAY),
            "period_end": str(TODAY),
            "source": "planted",
        },
        ("PATCH", f"{p}/outcomes/{{outcome_id}}"): {"notes": "edited"},
    }


@pytest.fixture
def client(migrated_db, fake_hindsight) -> Iterator[TestClient]:  # noqa: ANN001
    c = build_api_client(
        migrated_db["app_url"],
        hindsight_base_url=fake_hindsight.url,
        hindsight_api_key="hk",
        hindsight_bank_prefix="be-test",
    )
    research = ResearchProviders(FakeSearch(), FakeExtract())
    llm = FakeLLM()
    c.app.dependency_overrides[get_research_providers] = lambda: research
    c.app.dependency_overrides[get_llm_provider] = lambda: llm
    with c:
        yield c


@pytest_asyncio.fixture
async def seeded(superuser: asyncpg.Connection) -> dict[str, Any]:
    owner, viewer, outsider, spare = [await create_auth_user(superuser) for _ in range(4)]
    one = superuser.fetchval
    company = await one(
        "insert into companies (name, industry, created_by) "
        "values ('Target', 'retail', $1) returning id",
        owner,
    )
    # The creator becomes owner via trigger; add the viewer.
    await superuser.execute(
        "insert into company_members (company_id, user_id, role) values ($1, $2, 'viewer')",
        company,
        viewer,
    )
    # The outsider is a real user with a company of their own.
    await one(
        "insert into companies (name, industry, created_by) "
        "values ('Outsider Co', 'retail', $1) returning id",
        outsider,
    )
    competitor = await one(
        "insert into competitors (company_id, name) values ($1, 'Rival') returning id", company
    )
    metric = await one(
        "insert into business_metrics (company_id, metric_name, metric_value) "
        "values ($1, 'Revenue', 10) returning id",
        company,
    )
    run = await one(
        "insert into research_runs (company_id, status) values ($1, 'completed') returning id",
        company,
    )
    analysis = await one(
        "insert into gap_analyses (company_id, research_run_id, status) "
        "values ($1, $2, 'completed') returning id",
        company,
        run,
    )
    rec = await one(
        "insert into recommendations (company_id, gap_analysis_id, title, "
        "description, status) values ($1, $2, 'R', 'd', 'accepted') returning id",
        company,
        analysis,
    )
    action = await one(
        "insert into business_actions (company_id, recommendation_id, title) "
        "values ($1, $2, 'A') returning id",
        company,
        rec,
    )
    outcome = await one(
        "insert into outcomes (company_id, recommendation_id, metric_name, "
        "observed_value, period_start, period_end, source) values "
        "($1, $2, 'm', 1, $3, $3, 's') returning id",
        company,
        rec,
        TODAY,
    )
    ids = {
        "company_id": company,
        "user_id": owner,
        "competitor_id": competitor,
        "metric_id": metric,
        "research_run_id": run,
        "analysis_id": analysis,
        "recommendation_id": rec,
        "action_id": action,
        "outcome_id": outcome,
        "spare_user": spare,
    }
    return {
        "ids": {k: str(v) for k, v in ids.items()},
        "owner": owner,
        "viewer": viewer,
        "outsider": outsider,
        "company": company,
    }


def operations(client: TestClient) -> list[tuple[str, str]]:
    ops = [(m.upper(), p) for p, item in client.app.openapi()["paths"].items() for m in item]
    assert len(ops) > 40  # sanity: the matrix really covers the API
    return ops


def call(
    client: TestClient, method: str, path: str, ids: dict[str, str], headers: dict[str, str] | None
) -> Any:
    url = path.format(**ids)
    body = _bodies(ids).get((method, path))
    if method in ("POST", "PATCH") and body is None:
        pytest.fail(f"no request body defined for {method} {path}: add one to _bodies()")
    return client.request(method, url, json=body, headers=headers or {})


async def snapshot(su: asyncpg.Connection, company: uuid.UUID) -> dict[str, Any]:
    tables = (
        "company_members",
        "competitors",
        "business_metrics",
        "research_runs",
        "gap_analyses",
        "recommendations",
        "business_actions",
        "outcomes",
        "recommendation_events",
    )
    counts = {
        t: await su.fetchval(
            f"select count(*) from {t} where company_id = $1",  # noqa: S608
            company,
        )
        for t in tables
    }
    rows = await su.fetchrow(
        "select c.name, r.status::text rs, a.title, o.notes, m.role::text mr "
        "from companies c join recommendations r on r.company_id = c.id "
        "join business_actions a on a.company_id = c.id join outcomes o on o.company_id = c.id "
        "join company_members m on m.company_id = c.id and m.role = 'owner' where c.id = $1",
        company,
    )
    return {**counts, **dict(rows)}


def test_every_route_requires_a_valid_token(client, seeded) -> None:  # noqa: ANN001
    attacker_key = ec.generate_private_key(ec.SECP256R1())  # right claims, wrong signer
    forged = auth_header(make_token(seeded["owner"], key=attacker_key))
    for method, path in operations(client):
        if path in PUBLIC:
            continue
        for headers in (None, forged, {"Authorization": "Basic dXNlcjpwYXNz"}):
            r = call(client, method, path, seeded["ids"], headers)
            assert r.status_code == 401, (method, path, headers, r.status_code, r.text)
            assert r.json()["error"]["code"] == "unauthenticated"


async def test_outsider_gets_404_everywhere_and_changes_nothing(  # noqa: ANN001
    client, seeded, superuser
) -> None:
    before = await snapshot(superuser, seeded["company"])
    headers = as_headers(seeded["outsider"])
    checked = 0
    for method, path in operations(client):
        if path in PUBLIC or (method, path) in CALLER_SCOPED:
            continue
        r = call(client, method, path, seeded["ids"], headers)
        assert r.status_code == 404, (method, path, r.status_code, r.text)
        checked += 1
    assert checked > 40
    listed = client.get("/api/v1/companies", headers=headers).json()
    assert [c["name"] for c in listed["items"]] == ["Outsider Co"]
    assert await snapshot(superuser, seeded["company"]) == before


async def test_viewer_cannot_write(client, seeded, superuser) -> None:  # noqa: ANN001
    before = await snapshot(superuser, seeded["company"])
    headers = as_headers(seeded["viewer"])
    for method, path in operations(client):
        if method == "GET" or path in PUBLIC or (method, path) in CALLER_SCOPED | VIEWER_POSTS:
            continue
        r = call(client, method, path, seeded["ids"], headers)
        assert r.status_code == 403, (method, path, r.status_code, r.text)
    # ...while reads work.
    for method, path in operations(client):
        if method == "GET" and "{" in path and path not in PUBLIC:
            r = call(client, method, path, seeded["ids"], headers)
            assert r.status_code == 200, (method, path, r.status_code, r.text)
    assert await snapshot(superuser, seeded["company"]) == before


def test_expired_token_is_rejected_everywhere(client, seeded) -> None:  # noqa: ANN001
    expired = auth_header(make_token(seeded["owner"], expires_in=-600))
    for method, path in operations(client):
        if path not in PUBLIC:
            r = call(client, method, path, seeded["ids"], expired)
            assert r.status_code == 401, (method, path, r.status_code)
