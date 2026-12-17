from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import make_settings

# The minimum a production instance must be given (no real hosts are contacted:
# the database URL points at a closed local port).
PRODUCTION = {
    "app_env": "production",
    "cors_allowed_origins": "https://app.example.com",
    "hindsight_base_url": "http://127.0.0.1:1",  # closed port: nothing is contacted
    "supabase_url": "https://ref.supabase.co",
    "database_url": "postgresql+asyncpg://u:p@127.0.0.1:1/db",
    "database_ssl_mode": "require",
}


def test_health_ok(client: TestClient) -> None:
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {
        "status": "ok",
        "service": "BusinessEdge AI",
        "version": "0.1.0",
        "environment": "test",
    }


def test_request_id_generated_and_echoed(client: TestClient) -> None:
    generated = client.get("/health").headers["X-Request-ID"]
    assert len(generated) == 32
    assert (
        client.get("/health", headers={"X-Request-ID": "abc-123"}).headers["X-Request-ID"]
        == "abc-123"
    )


def test_malformed_request_id_is_replaced(client: TestClient) -> None:
    resp = client.get("/health", headers={"X-Request-ID": "bad id\nwith newline"})
    assert resp.headers["X-Request-ID"] != "bad id\nwith newline"


def test_readiness_reports_booleans_only() -> None:
    settings = make_settings(tavily_api_key="tvly-secret-value")
    with TestClient(create_app(settings)) as c:
        resp = c.get("/health/ready")
    body = resp.json()
    assert resp.status_code == 503  # no database configured: cannot serve
    assert body["status"] == "unavailable"
    assert body["checks"] == {"database": "not_configured"}
    assert body["integrations"]["tavily"] is True
    assert body["integrations"]["openai"] is False
    assert "tvly-secret-value" not in resp.text


def test_openapi_available_outside_production(client: TestClient) -> None:
    assert client.get("/openapi.json").status_code == 200
    assert client.get("/docs").status_code == 200


def test_docs_disabled_in_production() -> None:
    settings = make_settings(**PRODUCTION)
    with TestClient(create_app(settings)) as c:
        assert c.get("/docs").status_code == 404
        assert c.get("/openapi.json").status_code == 404
        assert c.get("/health").status_code == 200
