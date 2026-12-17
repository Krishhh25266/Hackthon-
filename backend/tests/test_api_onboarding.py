"""Phase 3 endpoints end to end: companies, members, competitors, metrics."""

from __future__ import annotations

import uuid
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from fastapi.testclient import TestClient

from tests.conftest import as_headers, create_auth_user

pytestmark = pytest.mark.db

V1 = "/api/v1"
COMPANY = {
    "name": "Northwind Goods",
    "industry": "e-commerce",
    "description": "Sustainable home goods sold online.",
    "website": "https://northwind.example",
    "country": "IN",
    "operating_regions": ["IN", "AE"],
    "business_model": "D2C online retail",
    "value_proposition": "Eco-friendly goods delivered in 48 hours",
    "target_customers": [{"name": "Urban millennials"}],
    "products_services": [{"name": "Bamboo kitchenware", "category": "kitchen"}],
    "strategic_goals": [{"goal": "Grow repeat purchases", "target_metric": "repeat_rate"}],
    "competitors": [
        {
            "name": "Amazon",
            "website": "https://amazon.example",
            "relationship_type": "market_leader",
        },
        {"name": "Google Shopping", "relationship_type": "platform_ecosystem"},
    ],
}


@pytest_asyncio.fixture
async def users(superuser: asyncpg.Connection) -> dict[str, uuid.UUID]:
    return {
        name: await create_auth_user(superuser, f"{name}-{uuid.uuid4().hex[:6]}@t.co")
        for name in ("owner", "admin", "analyst", "viewer", "outsider", "spare")
    }


@pytest.fixture
def company(api: TestClient, users: dict[str, uuid.UUID]) -> dict[str, Any]:
    """A company created through the API, with members of every role."""
    resp = api.post(f"{V1}/companies", json=COMPANY, headers=as_headers(users["owner"]))
    assert resp.status_code == 201, resp.text
    body = resp.json()
    for role in ("admin", "analyst", "viewer"):
        r = api.post(
            f"{V1}/companies/{body['id']}/members",
            json={"user_id": str(users[role]), "role": role},
            headers=as_headers(users["owner"]),
        )
        assert r.status_code == 201, r.text
    return body


def url(company: dict[str, Any], suffix: str = "") -> str:
    return f"{V1}/companies/{company['id']}{suffix}"


# --- Companies -----------------------------------------------------------------------


def test_onboarding_creates_company_competitors_and_owner(
    api: TestClient, users: dict, company: dict
) -> None:
    assert company["my_role"] == "owner"
    assert company["website"] == "https://northwind.example/"
    assert company["products_services"][0]["name"] == "Bamboo kitchenware"
    assert company["memory_bank_id"] is None  # assigned when Hindsight is provisioned
    assert len(company["competitor_ids"]) == 2

    comps = api.get(url(company, "/competitors"), headers=as_headers(users["viewer"])).json()
    assert comps["total"] == 2
    assert {c["relationship_type"] for c in comps["items"]} == {
        "market_leader",
        "platform_ecosystem",
    }


def test_onboarding_is_atomic(api: TestClient, users: dict) -> None:
    bad = {**COMPANY, "name": "Atomic Co", "competitors": [{"name": "x" * 201}]}
    assert (
        api.post(f"{V1}/companies", json=bad, headers=as_headers(users["spare"])).status_code == 422
    )
    listed = api.get(f"{V1}/companies", headers=as_headers(users["spare"])).json()
    assert listed["total"] == 0


def test_create_rejects_unknown_and_server_fields(api: TestClient, users: dict) -> None:
    for extra in (
        {"memory_bank_id": "steal"},
        {"created_by": str(users["owner"])},
        {"id": str(uuid.uuid4())},
    ):
        resp = api.post(
            f"{V1}/companies", json={**COMPANY, **extra}, headers=as_headers(users["spare"])
        )
        assert resp.status_code == 422, extra


@pytest.mark.parametrize("website", ["ftp://x.example", "javascript:alert(1)", "not a url"])
def test_create_rejects_bad_websites(api: TestClient, users: dict, website: str) -> None:
    resp = api.post(
        f"{V1}/companies", json={**COMPANY, "website": website}, headers=as_headers(users["spare"])
    )
    assert resp.status_code == 422


def test_list_companies_paginates_and_scopes(api: TestClient, users: dict, company: dict) -> None:
    h = as_headers(users["owner"])
    api.post(f"{V1}/companies", json={"name": "Zeta Labs", "industry": "saas"}, headers=h)
    page1 = api.get(f"{V1}/companies?limit=1", headers=h).json()
    page2 = api.get(f"{V1}/companies?limit=1&offset=1", headers=h).json()
    assert page1["total"] == 2 and len(page1["items"]) == 1
    assert {page1["items"][0]["name"], page2["items"][0]["name"]} == {
        "Northwind Goods",
        "Zeta Labs",
    }
    assert api.get(f"{V1}/companies", headers=as_headers(users["outsider"])).json()["total"] == 0
    assert api.get(f"{V1}/companies?limit=500", headers=h).status_code == 422


def test_get_company_by_role(api: TestClient, users: dict, company: dict) -> None:
    resp = api.get(url(company), headers=as_headers(users["viewer"]))
    assert resp.status_code == 200 and resp.json()["my_role"] == "viewer"
    assert api.get(url(company), headers=as_headers(users["outsider"])).status_code == 404


def test_patch_company(api: TestClient, users: dict, company: dict) -> None:
    resp = api.patch(
        url(company),
        json={"description": "Updated", "operating_regions": ["IN"]},
        headers=as_headers(users["admin"]),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["description"] == "Updated"
    assert body["operating_regions"] == ["IN"]
    assert body["name"] == "Northwind Goods"  # untouched
    assert body["updated_at"] > company["updated_at"]


def test_patch_company_rules(api: TestClient, users: dict, company: dict) -> None:
    assert (
        api.patch(
            url(company), json={"description": "x"}, headers=as_headers(users["analyst"])
        ).status_code
        == 403
    )
    assert (
        api.patch(url(company), json={"name": None}, headers=as_headers(users["admin"])).status_code
        == 422
    )
    assert (
        api.patch(
            url(company), json={"memory_bank_id": "x"}, headers=as_headers(users["owner"])
        ).status_code
        == 422
    )
    # Clearing an optional field with null is allowed.
    resp = api.patch(url(company), json={"website": None}, headers=as_headers(users["owner"]))
    assert resp.status_code == 200 and resp.json()["website"] is None


def test_delete_company_owner_only_and_cascades(
    api: TestClient, users: dict, company: dict
) -> None:
    assert api.delete(url(company), headers=as_headers(users["admin"])).status_code == 403
    assert api.delete(url(company), headers=as_headers(users["owner"])).status_code == 204
    assert api.get(url(company), headers=as_headers(users["owner"])).status_code == 404
    cid = company["competitor_ids"][0]
    assert api.get(f"{V1}/competitors/{cid}", headers=as_headers(users["owner"])).status_code == 404


# --- Members --------------------------------------------------------------------------


def test_member_roster(api: TestClient, users: dict, company: dict) -> None:
    resp = api.get(url(company, "/members"), headers=as_headers(users["viewer"]))
    assert resp.status_code == 200
    roles = {m["user_id"]: m["role"] for m in resp.json()}
    assert roles[str(users["owner"])] == "owner"
    assert len(roles) == 4
    assert all(m["email"] for m in resp.json())


def test_add_member_rules(api: TestClient, users: dict, company: dict) -> None:
    add = url(company, "/members")
    spare = {"user_id": str(users["spare"]), "role": "analyst"}
    assert api.post(add, json=spare, headers=as_headers(users["analyst"])).status_code == 403
    assert (
        api.post(
            add, json={**spare, "role": "owner"}, headers=as_headers(users["admin"])
        ).status_code
        == 403
    )
    assert api.post(add, json=spare, headers=as_headers(users["admin"])).status_code == 201
    dup = api.post(add, json=spare, headers=as_headers(users["admin"]))
    assert dup.status_code == 409
    ghost = api.post(add, json={"user_id": str(uuid.uuid4())}, headers=as_headers(users["admin"]))
    assert ghost.status_code == 404
    assert ghost.json()["error"]["message"] == "User not found."


def test_role_changes(api: TestClient, users: dict, company: dict) -> None:
    m = lambda u: url(company, f"/members/{users[u]}")  # noqa: E731
    assert (
        api.patch(m("viewer"), json={"role": "analyst"}, headers=as_headers(users["admin"])).json()[
            "role"
        ]
        == "analyst"
    )
    assert (
        api.patch(
            m("viewer"), json={"role": "owner"}, headers=as_headers(users["admin"])
        ).status_code
        == 403
    )
    assert (
        api.patch(
            m("owner"), json={"role": "admin"}, headers=as_headers(users["admin"])
        ).status_code
        == 403
    )
    last = api.patch(m("owner"), json={"role": "admin"}, headers=as_headers(users["owner"]))
    assert last.status_code == 409
    assert "at least one owner" in last.json()["error"]["message"]
    # Promote a second owner; then the first may step down.
    assert (
        api.patch(
            m("admin"), json={"role": "owner"}, headers=as_headers(users["owner"])
        ).status_code
        == 200
    )
    assert (
        api.patch(
            m("owner"), json={"role": "admin"}, headers=as_headers(users["owner"])
        ).status_code
        == 200
    )
    assert (
        api.patch(
            url(company, f"/members/{uuid.uuid4()}"),
            json={"role": "viewer"},
            headers=as_headers(users["admin"]),
        ).status_code
        == 404
    )


def test_remove_and_leave(api: TestClient, users: dict, company: dict) -> None:
    m = lambda u: url(company, f"/members/{users[u]}")  # noqa: E731
    assert api.delete(m("analyst"), headers=as_headers(users["viewer"])).status_code == 403
    assert api.delete(m("viewer"), headers=as_headers(users["viewer"])).status_code == 204  # leave
    assert api.get(url(company), headers=as_headers(users["viewer"])).status_code == 404
    assert api.delete(m("analyst"), headers=as_headers(users["admin"])).status_code == 204
    assert api.delete(m("owner"), headers=as_headers(users["admin"])).status_code == 403
    assert api.delete(m("owner"), headers=as_headers(users["owner"])).status_code == 409


# --- Competitors -----------------------------------------------------------------------


def test_competitor_crud(api: TestClient, users: dict, company: dict) -> None:
    created = api.post(
        url(company, "/competitors"),
        json={
            "name": "Etsy",
            "relationship_type": "indirect",
            "geographic_market": "Global",
            "product_category": "handmade",
        },
        headers=as_headers(users["analyst"]),
    )
    assert created.status_code == 201, created.text
    cid = created.json()["id"]
    one = f"{V1}/competitors/{cid}"

    assert api.get(one, headers=as_headers(users["viewer"])).json()["name"] == "Etsy"
    upd = api.patch(
        one, json={"relationship_type": "substitute"}, headers=as_headers(users["analyst"])
    )
    assert upd.status_code == 200 and upd.json()["relationship_type"] == "substitute"
    assert (
        api.patch(one, json={"name": None}, headers=as_headers(users["analyst"])).status_code == 422
    )
    assert api.delete(one, headers=as_headers(users["analyst"])).status_code == 403
    assert api.delete(one, headers=as_headers(users["admin"])).status_code == 204
    assert api.get(one, headers=as_headers(users["admin"])).status_code == 404


def test_competitor_filters_and_validation(api: TestClient, users: dict, company: dict) -> None:
    h = as_headers(users["viewer"])
    leaders = api.get(url(company, "/competitors?relationship_type=market_leader"), headers=h)
    assert [c["name"] for c in leaders.json()["items"]] == ["Amazon"]
    assert (
        api.get(url(company, "/competitors?relationship_type=frenemy"), headers=h).status_code
        == 422
    )
    bad = api.post(
        url(company, "/competitors"),
        json={"name": "X", "relationship_type": "frenemy"},
        headers=as_headers(users["analyst"]),
    )
    assert bad.status_code == 422
    assert (
        api.post(
            url(company, "/competitors"), json={"name": "X"}, headers=as_headers(users["viewer"])
        ).status_code
        == 403
    )


def test_competitors_are_isolated_between_companies(
    api: TestClient, users: dict, company: dict
) -> None:
    other = api.post(
        f"{V1}/companies",
        json={"name": "Other", "industry": "saas"},
        headers=as_headers(users["outsider"]),
    ).json()
    cid = company["competitor_ids"][0]
    h = as_headers(users["outsider"])
    # Same 404 as a non-existent ID: competitor IDs can't be probed.
    for method in ("get", "patch", "delete"):
        kwargs = {"json": {"name": "pwned"}} if method == "patch" else {}
        resp = getattr(api, method)(f"{V1}/competitors/{cid}", headers=h, **kwargs)
        assert resp.status_code == 404, method
        assert resp.json()["error"]["message"] == "Competitor not found."
    assert (
        api.get(f"{V1}/competitors/{uuid.uuid4()}", headers=h).json()["error"]["message"]
        == "Competitor not found."
    )
    # Outsider's own list doesn't include them.
    assert api.get(f"{V1}/companies/{other['id']}/competitors", headers=h).json()["total"] == 0
    # And the original is untouched.
    assert (
        api.get(f"{V1}/competitors/{cid}", headers=as_headers(users["owner"])).json()["name"]
        == "Amazon"
    )


# --- Metrics -------------------------------------------------------------------------------


def test_metrics(api: TestClient, users: dict, company: dict) -> None:
    body = {
        "metrics": [
            {
                "metric_name": "conversion_rate",
                "metric_value": "2.4",
                "unit": "%",
                "period_start": "2026-10-01",
                "period_end": "2026-10-31",
                "source": "GA4",
            },
            {
                "metric_name": "conversion_rate",
                "metric_value": "2.9",
                "unit": "%",
                "period_start": "2026-11-01",
                "period_end": "2026-11-30",
                "source": "GA4",
            },
            {
                "metric_name": "aov",
                "metric_value": "41.50",
                "unit": "USD",
                "metadata": {"note": "x"},
            },
        ]
    }
    created = api.post(url(company, "/metrics"), json=body, headers=as_headers(users["analyst"]))
    assert created.status_code == 201, created.text
    assert created.json()[2]["metadata"] == {"note": "x"}

    conv = api.get(
        url(company, "/metrics?metric_name=conversion_rate"), headers=as_headers(users["viewer"])
    ).json()
    assert conv["total"] == 2
    assert conv["items"][0]["period_start"] == "2026-11-01"  # newest first
    assert conv["items"][0]["metric_value"] == "2.9"

    mid = created.json()[0]["id"]
    assert (
        api.delete(
            url(company, f"/metrics/{mid}"), headers=as_headers(users["analyst"])
        ).status_code
        == 403
    )
    assert (
        api.delete(url(company, f"/metrics/{mid}"), headers=as_headers(users["admin"])).status_code
        == 204
    )


@pytest.mark.parametrize(
    "metric",
    [
        {"metric_name": "x", "metric_value": "NaN"},
        {
            "metric_name": "x",
            "metric_value": "1",
            "period_start": "2026-02-01",
            "period_end": "2026-01-01",
        },
        {"metric_name": "", "metric_value": "1"},
    ],
)
def test_metric_validation(api: TestClient, users: dict, company: dict, metric: dict) -> None:
    resp = api.post(
        url(company, "/metrics"), json={"metrics": [metric]}, headers=as_headers(users["analyst"])
    )
    assert resp.status_code == 422


# --- Transaction semantics ------------------------------------------------------------------


def test_commit_happens_before_response(migrated_db: dict, users: dict) -> None:
    """A client must never get 2xx for a write whose commit hasn't happened."""
    from tests.conftest import build_api_client

    events: list[str] = []
    client = build_api_client(migrated_db["app_url"])
    app = client.app

    from app.db.database import Database

    original = Database.tenant_session

    def spy(self: Database, user: Any):  # noqa: ANN202
        cm = original(self, user)

        class Wrapped:
            async def __aenter__(self_inner):  # noqa: ANN001, ANN204
                return await cm.__aenter__()

            async def __aexit__(self_inner, *exc: Any):  # noqa: ANN001, ANN204
                result = await cm.__aexit__(*exc)
                events.append("committed")
                return result

        return Wrapped()

    async def mark_response(scope: Any, receive: Any, send: Any) -> None:
        async def wrapped_send(message: dict) -> None:
            if message["type"] == "http.response.start":
                events.append("response_start")
            await send(message)

        await inner(scope, receive, wrapped_send)

    inner = app.middleware_stack or app.build_middleware_stack()
    with client, pytest.MonkeyPatch.context() as mp:
        mp.setattr(Database, "tenant_session", spy)
        app.middleware_stack = None
        built = app.build_middleware_stack()
        inner = built
        app.middleware_stack = mark_response  # type: ignore[assignment]
        resp = client.post(
            f"{V1}/companies",
            json={"name": "Order Co", "industry": "x"},
            headers=as_headers(users["spare"]),
        )
    assert resp.status_code == 201
    assert events == ["committed", "response_start"]
