from __future__ import annotations

from collections.abc import Callable, Iterator

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app


def make_settings(**overrides: object) -> Settings:
    """Settings isolated from the developer's real .env and environment."""
    base: dict[str, object] = {"app_env": "test", "cors_allowed_origins": "http://localhost:3000"}
    base.update(overrides)
    return Settings(_env_file=None, **base)  # type: ignore[arg-type]


@pytest.fixture
def settings_factory() -> Callable[..., Settings]:
    return make_settings


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app(make_settings())) as c:
        yield c


# --- Database fixtures (integration tests) ---------------------------------------
#
# Set TEST_DATABASE_ADMIN_URL to a superuser DSN on a disposable Postgres 15+
# server, e.g. postgresql://postgres@localhost:54329/postgres
# (scripts/local_test_db.sh starts one). Tests marked `db` are skipped otherwise.

import os  # noqa: E402
import uuid  # noqa: E402
from collections.abc import AsyncIterator  # noqa: E402
from pathlib import Path  # noqa: E402

import asyncpg  # noqa: E402
import pytest_asyncio  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
STUB_SQL = Path(__file__).parent / "sql" / "supabase_stub.sql"
MIGRATIONS = sorted((ROOT / "supabase" / "migrations").glob("*.sql"))
ADMIN_URL = os.environ.get("TEST_DATABASE_ADMIN_URL")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if ADMIN_URL:
        return
    if os.environ.get("REQUIRE_DB_TESTS"):  # CI: a missing database must not pass silently
        raise pytest.UsageError("REQUIRE_DB_TESTS is set but TEST_DATABASE_ADMIN_URL is not.")
    skip = pytest.mark.skip(reason="TEST_DATABASE_ADMIN_URL not set")
    for item in items:
        if "db" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(scope="session")
def test_db_name() -> str:
    return f"be_test_{uuid.uuid4().hex[:8]}"


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def migrated_db(test_db_name: str) -> AsyncIterator[dict[str, str]]:
    """Fresh database with the Supabase stub + all migrations applied."""
    assert ADMIN_URL
    admin = await asyncpg.connect(ADMIN_URL)
    await admin.execute(f'create database "{test_db_name}"')
    await admin.close()

    base, _, _ = ADMIN_URL.rpartition("/")
    superuser_url = f"{base}/{test_db_name}"
    conn = await asyncpg.connect(superuser_url)
    try:
        await conn.execute(STUB_SQL.read_text())
        for migration in MIGRATIONS:
            await conn.execute(migration.read_text())
    finally:
        await conn.close()

    # The app connects as a non-superuser login role, as in production.
    host_part = base.split("://", 1)[1].split("@")[-1]
    app_url = f"postgresql+asyncpg://app_backend@{host_part}/{test_db_name}"
    yield {"superuser_url": superuser_url, "app_url": app_url}

    admin = await asyncpg.connect(ADMIN_URL)
    await admin.execute(f'drop database if exists "{test_db_name}" with (force)')
    await admin.close()


@pytest_asyncio.fixture(loop_scope="session")
async def superuser(migrated_db: dict[str, str]) -> AsyncIterator[asyncpg.Connection]:
    conn = await asyncpg.connect(migrated_db["superuser_url"])
    yield conn
    await conn.close()


async def create_auth_user(conn: asyncpg.Connection, email: str | None = None) -> uuid.UUID:
    uid = uuid.uuid4()
    await conn.execute(
        "insert into auth.users (id, email) values ($1, $2)", uid, email or f"{uid.hex[:8]}@t.co"
    )
    return uid


def build_api_client(app_url: str, **settings: object) -> TestClient:
    """App wired to the test database, with a local key standing in for Supabase JWKS."""
    from app.core.security import SupabaseJWTVerifier, get_jwt_verifier
    from tests.auth_helpers import AUDIENCE, ISSUER, FakeKeySource

    app = create_app(
        make_settings(database_url=app_url, supabase_url="https://test-ref.supabase.co", **settings)
    )
    verifier = SupabaseJWTVerifier(issuer=ISSUER, audience=AUDIENCE, key_source=FakeKeySource())
    app.dependency_overrides[get_jwt_verifier] = lambda: verifier
    return TestClient(app)


@pytest.fixture
def api(migrated_db: dict[str, str]) -> Iterator[TestClient]:
    with build_api_client(migrated_db["app_url"]) as c:
        yield c


def as_headers(uid: uuid.UUID) -> dict[str, str]:
    from tests.auth_helpers import auth_header, make_token

    return auth_header(make_token(uid))


@pytest.fixture(scope="session")
def _hindsight_server():  # noqa: ANN202
    from tests.fake_hindsight import start_fake_hindsight

    fake, stop = start_fake_hindsight()
    yield fake
    stop()


@pytest.fixture
def fake_hindsight(_hindsight_server):  # noqa: ANN001, ANN201
    _hindsight_server.reset()
    return _hindsight_server
