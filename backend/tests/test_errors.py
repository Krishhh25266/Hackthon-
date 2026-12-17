import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy.exc import DBAPIError

from app.core.exceptions import ConfigurationError, NotFoundError
from app.main import create_app
from tests.conftest import make_settings


class Payload(BaseModel):
    name: str


def _client_with_test_routes() -> TestClient:
    app = create_app(make_settings())
    r = APIRouter()

    @r.get("/_t/not-found")
    async def nf() -> None:
        raise NotFoundError("Company not found.", details={"company_id": "x"})

    @r.get("/_t/unconfigured")
    async def unconf() -> None:
        raise ConfigurationError("The 'tavily' integration is not configured.")

    @r.get("/_t/boom")
    async def boom() -> None:
        raise RuntimeError("database password is hunter2")

    @r.get("/_t/db/{sqlstate}")
    async def db(sqlstate: str) -> None:
        class Orig(Exception):
            pass

        orig = Orig("duplicate key (email)=(ceo@acme.co) in constraint secret_idx")
        orig.sqlstate = sqlstate  # type: ignore[attr-defined]
        raise DBAPIError("insert into users values ('ceo@acme.co')", {}, orig)

    @r.post("/_t/validate")
    async def validate(p: Payload) -> Payload:
        return p

    app.include_router(r)
    return TestClient(app, raise_server_exceptions=False)


def test_app_error_envelope() -> None:
    resp = _client_with_test_routes().get("/_t/not-found")
    assert resp.status_code == 404
    err = resp.json()["error"]
    assert err["code"] == "not_found"
    assert err["details"] == {"company_id": "x"}
    assert err["request_id"]


def test_configuration_error_is_503() -> None:
    resp = _client_with_test_routes().get("/_t/unconfigured")
    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "integration_not_configured"


def test_unhandled_error_does_not_leak_internals() -> None:
    resp = _client_with_test_routes().get("/_t/boom")
    assert resp.status_code == 500
    assert resp.json()["error"]["code"] == "internal_error"
    assert "hunter2" not in resp.text


def test_validation_error_envelope() -> None:
    resp = _client_with_test_routes().post("/_t/validate", json={})
    assert resp.status_code == 422
    err = resp.json()["error"]
    assert err["code"] == "validation_error"
    assert err["details"]["errors"][0]["loc"] == ["body", "name"]


def test_unknown_route_uses_envelope(client: TestClient) -> None:
    resp = client.get("/api/v1/does-not-exist")
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "not_found"


@pytest.mark.parametrize(
    ("sqlstate", "status", "code"),
    [
        ("23505", 409, "conflict"),
        ("23503", 409, "conflict"),
        ("23514", 422, "constraint_violation"),
        ("23502", 422, "constraint_violation"),
        ("22001", 422, "constraint_violation"),
        ("42501", 403, "permission_denied"),
        ("XX000", 500, "internal_error"),
    ],
)
def test_database_errors_are_mapped_without_leaking(sqlstate: str, status: int, code: str) -> None:
    resp = _client_with_test_routes().get(f"/_t/db/{sqlstate}")
    assert resp.status_code == status
    assert resp.json()["error"]["code"] == code
    for leaked in ("ceo@acme.co", "secret_idx", "insert into"):
        assert leaked not in resp.text
