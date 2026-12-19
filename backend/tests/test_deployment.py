"""Phase 8: production configuration guards, readiness probing, TLS options, request
size limits and response security headers."""

from __future__ import annotations

import ssl
from collections.abc import Iterator

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient
from pydantic import BaseModel, ValidationError

from app.db.database import _ssl_option
from app.main import create_app
from tests.conftest import build_api_client, make_settings
from tests.test_health import PRODUCTION


@pytest.mark.parametrize(
    ("missing", "message"),
    [
        ({"supabase_url": None}, "SUPABASE_URL"),
        ({"database_url": None}, "DATABASE_URL"),
        ({"hindsight_base_url": None}, "HINDSIGHT_API_URL"),
        ({"database_ssl_mode": "prefer"}, "DATABASE_SSL_MODE"),
        ({"database_ssl_mode": "disable"}, "DATABASE_SSL_MODE"),
        ({"cors_allowed_origins": "*"}, "CORS"),
        ({"app_debug": True}, "APP_DEBUG"),
    ],
)
def test_production_refuses_unsafe_configuration(missing: dict, message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        make_settings(**{**PRODUCTION, **{k: v for k, v in missing.items()}})


def test_production_minimum_is_accepted() -> None:
    assert make_settings(**PRODUCTION).is_production


def test_ssl_options() -> None:
    assert _ssl_option(make_settings()) == "prefer"
    assert _ssl_option(make_settings(database_ssl_mode="require")) == "require"
    with pytest.raises(ValidationError, match="DATABASE_SSL_ROOT_CERT"):
        make_settings(database_ssl_mode="verify-full")
    ca = ssl.get_default_verify_paths().cafile or "/etc/ssl/certs/ca-certificates.crt"
    ctx = _ssl_option(make_settings(database_ssl_mode="verify-full", database_ssl_root_cert=ca))
    assert isinstance(ctx, ssl.SSLContext)
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname


# --- HTTP guards -----------------------------------------------------------------------------


class Body(BaseModel):
    text: str


@pytest.fixture
def guarded() -> Iterator[TestClient]:
    app = create_app(make_settings(max_request_body_bytes=2048))
    r = APIRouter()

    @r.post("/_t/echo")
    async def echo(body: Body) -> dict[str, int]:
        return {"length": len(body.text)}

    app.include_router(r)
    with TestClient(app) as c:
        yield c


def test_body_limit_with_content_length(guarded: TestClient) -> None:
    assert guarded.post("/_t/echo", json={"text": "a" * 1000}).json() == {"length": 1000}
    r = guarded.post("/_t/echo", json={"text": "a" * 5000})
    assert r.status_code == 413
    assert r.json()["error"]["code"] == "payload_too_large"
    assert r.headers["X-Request-ID"]


def test_body_limit_for_chunked_bodies(guarded: TestClient) -> None:
    def chunks(n: int) -> Iterator[bytes]:
        yield b'{"text": "'
        for _ in range(n):
            yield b"a" * 512
        yield b'"}'

    headers = {"Content-Type": "application/json"}
    ok = guarded.post("/_t/echo", content=chunks(2), headers=headers)
    assert ok.status_code == 200 and ok.json() == {"length": 1024}
    big = guarded.post("/_t/echo", content=chunks(10), headers=headers)
    assert big.status_code == 413


def test_bad_content_length_is_refused(guarded: TestClient) -> None:
    r = guarded.post("/_t/echo", content=b"{}", headers={"Content-Length": "-1"})
    assert r.status_code in (400, 413)


def test_security_headers(client: TestClient) -> None:
    h = client.get("/health").headers
    assert h["X-Content-Type-Options"] == "nosniff"
    assert h["X-Frame-Options"] == "DENY"
    assert h["Referrer-Policy"] == "no-referrer"
    assert h["Cache-Control"] == "no-store"
    assert "Strict-Transport-Security" not in h  # only in production
    err = client.get("/api/v1/me").headers  # error responses too
    assert err["Cache-Control"] == "no-store" and err["X-Content-Type-Options"] == "nosniff"
    with TestClient(create_app(make_settings(**PRODUCTION))) as prod:
        assert "max-age=" in prod.get("/health").headers["Strict-Transport-Security"]


# --- Readiness -------------------------------------------------------------------------------


def test_readiness_unavailable_when_database_unreachable() -> None:
    with TestClient(create_app(make_settings(**PRODUCTION))) as c:
        r = c.get("/health/ready")
    assert r.status_code == 503
    assert r.json()["status"] == "unavailable" and r.json()["checks"]["database"] == "failed"
    assert "127.0.0.1" not in r.text and "u:p" not in r.text


@pytest.mark.db
def test_readiness_with_live_database(migrated_db, fake_hindsight) -> None:  # noqa: ANN001
    with build_api_client(migrated_db["app_url"]) as c:
        r = c.get("/health/ready")
    body = r.json()
    assert r.status_code == 200
    assert body["checks"] == {"database": "ok", "database_roles": "ok", "database_schema": "ok"}
    assert body["status"] == "degraded"  # AI / research / memory keys absent in tests
    everything = dict(
        openai_api_key="k",
        openai_model="m",
        tavily_api_key="t",
        firecrawl_api_key="f",
        hindsight_api_key="hk-secret-value",
    )
    with build_api_client(
        migrated_db["app_url"], hindsight_base_url=fake_hindsight.url, **everything
    ) as c:
        r = c.get("/health/ready")
        assert r.json()["status"] == "ready", r.text
        assert r.json()["checks"]["memory"] == "ok" and r.json()["checks"]["memory_auth"] == "ok"
        assert "hk-secret-value" not in r.text
        calls = len(fake_hindsight.calls("list_banks"))
        c.get("/health/ready")
        assert len(fake_hindsight.calls("list_banks")) == calls  # cached, not re-probed


@pytest.mark.db
def test_readiness_degrades_when_memory_fails(migrated_db, fake_hindsight) -> None:  # noqa: ANN001
    # Unreachable memory: API still serves (200), reported as degraded.
    with build_api_client(migrated_db["app_url"], hindsight_base_url="http://127.0.0.1:1") as c:
        r = c.get("/health/ready")
    assert r.status_code == 200 and r.json()["status"] == "degraded"
    assert r.json()["checks"]["memory"] == "failed" and "memory_auth" not in r.json()["checks"]
    # Reachable but the key is rejected.
    fake_hindsight.fail["list_banks"] = 401
    with build_api_client(migrated_db["app_url"], hindsight_base_url=fake_hindsight.url) as c:
        r = c.get("/health/ready")
    assert r.status_code == 200 and r.json()["status"] == "degraded"
    assert r.json()["checks"]["memory"] == "ok" and r.json()["checks"]["memory_auth"] == "failed"
    assert "SECRET-DETAIL" not in r.text


@pytest.mark.db
async def test_readiness_catches_missing_role_grants(migrated_db, superuser) -> None:  # noqa: ANN001
    # A login role that was never granted authenticated/service_role.
    await superuser.execute("drop role if exists lonely_backend")
    await superuser.execute("create role lonely_backend login")
    url = migrated_db["app_url"].replace("app_backend@", "lonely_backend@")
    try:
        with build_api_client(url) as c:
            r = c.get("/health/ready")
        assert r.status_code == 503
        assert r.json()["checks"] == {"database": "ok", "database_roles": "failed"}
    finally:
        await superuser.execute("drop role lonely_backend")


@pytest.mark.db
def test_readiness_catches_missing_migrations(migrated_db, monkeypatch) -> None:  # noqa: ANN001
    import app.db.database as database

    monkeypatch.setattr(
        database, "SCHEMA_SENTINELS", (*database.SCHEMA_SENTINELS, "public.not_migrated_yet")
    )
    with build_api_client(migrated_db["app_url"]) as c:
        r = c.get("/health/ready")
    assert r.status_code == 503 and r.json()["checks"]["database_schema"] == "failed"


def test_schema_sentinels_cover_every_migration_that_adds_tables() -> None:
    import re

    from app.db.database import SCHEMA_SENTINELS
    from tests.conftest import MIGRATIONS

    for path in MIGRATIONS:
        tables = set(re.findall(r"create table (public\.\w+)", path.read_text()))
        if tables:
            assert tables & set(SCHEMA_SENTINELS), (
                f"add a table from {path.name} to SCHEMA_SENTINELS"
            )
