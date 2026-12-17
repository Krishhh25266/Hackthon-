"""End-to-end: bearer token → JWT verification → tenant session → RLS → response."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from fastapi import APIRouter, Depends
from fastapi.testclient import TestClient

from app.api.deps import CompanyAccess, require_company_role
from app.core.security import SupabaseJWTVerifier, get_jwt_verifier
from app.db.models import MemberRole
from app.main import create_app
from tests.auth_helpers import AUDIENCE, ISSUER, FakeKeySource, auth_header, make_token
from tests.conftest import create_auth_user, make_settings

pytestmark = pytest.mark.db


@pytest.fixture
def client(migrated_db: dict[str, str]) -> Iterator[TestClient]:
    app = create_app(
        make_settings(
            database_url=migrated_db["app_url"], supabase_url="https://test-ref.supabase.co"
        )
    )
    verifier = SupabaseJWTVerifier(issuer=ISSUER, audience=AUDIENCE, key_source=FakeKeySource())
    app.dependency_overrides[get_jwt_verifier] = lambda: verifier

    router = APIRouter(prefix="/api/v1")

    @router.get("/companies/{company_id}/_read")
    async def read(access: CompanyAccess = Depends(require_company_role())) -> dict[str, Any]:
        return {"company_id": str(access.company_id), "role": access.role.value}

    @router.post("/companies/{company_id}/_write")
    async def write(
        access: CompanyAccess = Depends(require_company_role(MemberRole.ANALYST)),
    ) -> dict[str, str]:
        return {"ok": "yes"}

    app.include_router(router)
    with TestClient(app) as c:
        yield c


@pytest_asyncio.fixture
async def world(superuser: asyncpg.Connection) -> dict[str, uuid.UUID]:
    owner = await create_auth_user(superuser, "owner@acme.co")
    viewer = await create_auth_user(superuser)
    outsider = await create_auth_user(superuser)
    company = await superuser.fetchval(
        "insert into companies (name, industry, created_by) "
        "values ('Acme', 'saas', $1) returning id",
        owner,
    )
    await superuser.execute(
        "insert into company_members (company_id, user_id, role) values ($1, $2, 'viewer')",
        company,
        viewer,
    )
    return {"owner": owner, "viewer": viewer, "outsider": outsider, "company": company}


def h(uid: uuid.UUID) -> dict[str, str]:
    return auth_header(make_token(uid))


def test_me_lists_memberships(client: TestClient, world: dict) -> None:
    resp = client.get("/api/v1/me", headers=h(world["owner"]))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["id"] == str(world["owner"])
    assert body["memberships"] == [
        {"company_id": str(world["company"]), "company_name": "Acme", "role": "owner"}
    ]


def test_me_for_user_without_companies(client: TestClient, world: dict) -> None:
    resp = client.get("/api/v1/me", headers=h(world["outsider"]))
    assert resp.status_code == 200
    assert resp.json()["memberships"] == []


def test_me_requires_token(client: TestClient) -> None:
    assert client.get("/api/v1/me").status_code == 401


def test_member_can_read(client: TestClient, world: dict) -> None:
    resp = client.get(f"/api/v1/companies/{world['company']}/_read", headers=h(world["viewer"]))
    assert resp.status_code == 200
    assert resp.json()["role"] == "viewer"


def test_non_member_gets_404_not_403(client: TestClient, world: dict) -> None:
    resp = client.get(f"/api/v1/companies/{world['company']}/_read", headers=h(world["outsider"]))
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "not_found"


def test_unknown_company_is_also_404(client: TestClient, world: dict) -> None:
    resp = client.get(f"/api/v1/companies/{uuid.uuid4()}/_read", headers=h(world["owner"]))
    assert resp.status_code == 404


def test_insufficient_role_is_403(client: TestClient, world: dict) -> None:
    resp = client.post(f"/api/v1/companies/{world['company']}/_write", headers=h(world["viewer"]))
    assert resp.status_code == 403
    assert resp.json()["error"]["details"] == {"required_role": "analyst", "your_role": "viewer"}


def test_sufficient_role_passes(client: TestClient, world: dict) -> None:
    resp = client.post(f"/api/v1/companies/{world['company']}/_write", headers=h(world["owner"]))
    assert resp.status_code == 200


def test_malformed_company_id_is_422(client: TestClient, world: dict) -> None:
    resp = client.get("/api/v1/companies/not-a-uuid/_read", headers=h(world["owner"]))
    assert resp.status_code == 422


def test_forged_token_cannot_reach_db(client: TestClient, world: dict) -> None:
    from tests.auth_helpers import other_private_key

    token = make_token(world["owner"], key=other_private_key())
    resp = client.get(f"/api/v1/companies/{world['company']}/_read", headers=auth_header(token))
    assert resp.status_code == 401
