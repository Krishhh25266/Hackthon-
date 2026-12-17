"""Row Level Security and tenant-integrity tests against the real migration.

Runs through app.db.database.Database exactly as request handlers do, so this
covers both the SQL policies and the backend's tenant-session mechanism.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.security import CurrentUser
from app.db.database import Database
from tests.conftest import create_auth_user

pytestmark = pytest.mark.db


def as_user(uid: uuid.UUID) -> CurrentUser:
    claims = {"sub": str(uid), "role": "authenticated", "aud": "authenticated"}
    return CurrentUser(id=uid, email=None, is_anonymous=False, session_id=None, claims=claims)


@pytest_asyncio.fixture
async def db(migrated_db: dict[str, str]) -> AsyncIterator[Database]:
    database = Database(create_async_engine(migrated_db["app_url"], pool_size=2))
    yield database
    await database.dispose()


async def q(db: Database, uid: uuid.UUID, sql: str, **params: Any) -> list[Any]:
    async with db.tenant_session(as_user(uid)) as s:
        result = await s.execute(text(sql), params)
        return list(result.all()) if result.returns_rows else []


async def create_company(db: Database, uid: uuid.UUID, name: str = "Acme") -> uuid.UUID:
    rows = await q(
        db, uid, "insert into companies (name, industry) values (:n, 'retail') returning id", n=name
    )
    return rows[0][0]


async def add_member(su: asyncpg.Connection, company: uuid.UUID, uid: uuid.UUID, role: str) -> None:
    await su.execute(
        "insert into company_members (company_id, user_id, role) values ($1, $2, $3)",
        company,
        uid,
        role,
    )


@pytest_asyncio.fixture
async def tenants(db: Database, superuser: asyncpg.Connection) -> dict[str, Any]:
    """Two companies; company A has members of every role."""
    owner_a = await create_auth_user(superuser)
    owner_b = await create_auth_user(superuser)
    a = await create_company(db, owner_a, "Company A")
    b = await create_company(db, owner_b, "Company B")
    users = {"owner_a": owner_a, "owner_b": owner_b}
    for role in ("viewer", "analyst", "admin"):
        users[role] = await create_auth_user(superuser)
        await add_member(superuser, a, users[role], role)
    users["outsider"] = await create_auth_user(superuser)
    comp_b = (
        await q(
            db,
            owner_b,
            "insert into competitors (company_id, name) values (:c, 'B rival') returning id",
            c=b,
        )
    )[0][0]
    return {"a": a, "b": b, "comp_b": comp_b, **users}


# --- Company creation ------------------------------------------------------------


async def test_creator_becomes_owner_and_profile_exists(db: Database, tenants: dict) -> None:
    rows = await q(
        db,
        tenants["owner_a"],
        "select role from company_members where company_id = :c and user_id = :u",
        c=tenants["a"],
        u=tenants["owner_a"],
    )
    assert rows == [("owner",)]
    profiles = await q(
        db, tenants["owner_a"], "select id from profiles where id = :u", u=tenants["owner_a"]
    )
    assert len(profiles) == 1


async def test_cannot_create_company_on_behalf_of_someone_else(db: Database, tenants: dict) -> None:
    with pytest.raises(DBAPIError, match="row-level security"):
        await q(
            db,
            tenants["outsider"],
            "insert into companies (name, industry, created_by) values ('X', 'y', :u)",
            u=tenants["owner_a"],
        )


# --- Cross-tenant isolation ----------------------------------------------------------


async def test_outsider_sees_nothing(db: Database, tenants: dict) -> None:
    for table in ("companies", "company_members", "competitors"):
        assert await q(db, tenants["outsider"], f"select * from {table}") == []  # noqa: S608


async def test_owner_sees_only_own_company(db: Database, tenants: dict) -> None:
    names = await q(db, tenants["owner_a"], "select name from companies")
    assert names == [("Company A",)]
    assert (
        await q(
            db,
            tenants["owner_a"],
            "select * from competitors where company_id = :b",
            b=tenants["b"],
        )
        == []
    )


async def test_cross_tenant_writes_blocked(db: Database, tenants: dict) -> None:
    owner_a, b = tenants["owner_a"], tenants["b"]
    # update/delete silently match zero rows under RLS
    async with db.tenant_session(as_user(owner_a)) as s:
        assert (
            await s.execute(text("update companies set name='pwned' where id=:b"), {"b": b})
        ).rowcount == 0
        assert (
            await s.execute(text("delete from competitors where company_id=:b"), {"b": b})
        ).rowcount == 0
    with pytest.raises(DBAPIError, match="row-level security"):
        await q(db, owner_a, "insert into competitors (company_id, name) values (:b, 'x')", b=b)
    with pytest.raises(DBAPIError, match="row-level security"):
        await q(
            db,
            owner_a,
            "insert into company_members (company_id, user_id, role) values (:b, :u, 'owner')",
            b=b,
            u=owner_a,
        )


async def test_cannot_move_row_to_another_company(db: Database, tenants: dict) -> None:
    rid = (
        await q(
            db,
            tenants["owner_a"],
            "insert into competitors (company_id, name) values (:a, 'r') returning id",
            a=tenants["a"],
        )
    )[0][0]
    with pytest.raises(DBAPIError, match="row-level security"):
        await q(
            db,
            tenants["owner_a"],
            "update competitors set company_id=:b where id=:r",
            b=tenants["b"],
            r=rid,
        )


# --- Role ladder ------------------------------------------------------------------------


async def test_viewer_reads_but_cannot_write(db: Database, tenants: dict) -> None:
    assert len(await q(db, tenants["viewer"], "select * from companies")) == 1
    with pytest.raises(DBAPIError, match="row-level security"):
        await q(
            db,
            tenants["viewer"],
            "insert into competitors (company_id, name) values (:a, 'x')",
            a=tenants["a"],
        )


async def test_analyst_writes_but_cannot_delete_or_edit_company(
    db: Database, tenants: dict
) -> None:
    a, analyst = tenants["a"], tenants["analyst"]
    await q(
        db, analyst, "insert into competitors (company_id, name) values (:a, 'by analyst')", a=a
    )
    async with db.tenant_session(as_user(analyst)) as s:
        assert (
            await s.execute(text("delete from competitors where company_id=:a"), {"a": a})
        ).rowcount == 0
        assert (
            await s.execute(text("update companies set name='n' where id=:a"), {"a": a})
        ).rowcount == 0


async def test_admin_manages_but_cannot_create_owners(
    db: Database, tenants: dict, superuser: asyncpg.Connection
) -> None:
    a, admin = tenants["a"], tenants["admin"]
    async with db.tenant_session(as_user(admin)) as s:
        assert (
            await s.execute(text("update companies set name='Company A2' where id=:a"), {"a": a})
        ).rowcount == 1
    newbie = await create_auth_user(superuser)
    await q(
        db,
        admin,
        "insert into company_members (company_id, user_id, role) values (:a, :u, 'analyst')",
        a=a,
        u=newbie,
    )
    with pytest.raises(DBAPIError, match="row-level security"):
        await q(db, admin, "update company_members set role='owner' where user_id=:u", u=newbie)
    # …but an owner can.
    await q(
        db, tenants["owner_a"], "update company_members set role='owner' where user_id=:u", u=newbie
    )


async def test_only_owner_deletes_company(db: Database, tenants: dict) -> None:
    async with db.tenant_session(as_user(tenants["admin"])) as s:
        assert (
            await s.execute(text("delete from companies where id=:a"), {"a": tenants["a"]})
        ).rowcount == 0


async def test_last_owner_cannot_leave_or_be_demoted(db: Database, tenants: dict) -> None:
    with pytest.raises(DBAPIError, match="at least one owner"):
        await q(
            db,
            tenants["owner_b"],
            "update company_members set role='admin' where user_id=:u",
            u=tenants["owner_b"],
        )
    with pytest.raises(DBAPIError, match="at least one owner"):
        await q(
            db,
            tenants["owner_b"],
            "delete from company_members where user_id=:u",
            u=tenants["owner_b"],
        )


async def test_owner_delete_cascades(db: Database, tenants: dict) -> None:
    await q(db, tenants["owner_b"], "delete from companies where id=:b", b=tenants["b"])
    assert await q(db, tenants["owner_b"], "select * from company_members") == []


# --- Protected columns & integrity -----------------------------------------------------


async def test_protected_columns_not_updatable(db: Database, tenants: dict) -> None:
    with pytest.raises(DBAPIError, match="permission denied"):
        await q(db, tenants["owner_a"], "update companies set memory_bank_id='other-bank'")
    with pytest.raises(DBAPIError, match="permission denied"):
        await q(
            db, tenants["owner_a"], "update company_members set user_id=:u", u=tenants["outsider"]
        )


async def test_composite_fk_blocks_cross_company_references(db: Database, tenants: dict) -> None:
    # Even service_role (which bypasses RLS) cannot attach company A evidence to B's competitor.
    async with db.service_session() as s:
        with pytest.raises(DBAPIError, match="foreign key"):
            await s.execute(
                text(
                    "insert into evidence (company_id, competitor_id, category, claim, confidence) "
                    "values (:a, :cb, 'pricing', 'x', 0.5)"
                ),
                {"a": tenants["a"], "cb": tenants["comp_b"]},
            )


async def test_verified_evidence_requires_source(db: Database, tenants: dict) -> None:
    # Evidence is written by the backend (service role); the constraint still applies there.
    with pytest.raises(DBAPIError, match="check constraint"):
        async with db.service_session() as s:
            await s.execute(
                text(
                    "insert into evidence (company_id, category, claim, confidence, "
                    "verification_status) values (:a, 'pricing', 'x', 0.9, 'verified')"
                ),
                {"a": tenants["a"]},
            )


@pytest.mark.parametrize(
    "sql",
    [
        "insert into evidence (company_id, category, claim, confidence) "
        "values (:a, 'pricing', 'planted', 1)",
        "update evidence set verification_status = 'verified'",
        "insert into research_runs (company_id, status) values (:a, 'completed')",
        "update research_runs set stats = '{}'",
        "insert into source_documents (company_id, url, source_type, provider, "
        "retrieval_method) values (:a, 'https://x.example', 'web', 'tavily', 'search')",
        "update source_documents set title = 'x'",
        "insert into memory_events (company_id, operation, status) "
        "values (:a, 'retain', 'succeeded')",
        "update memory_events set status = 'failed'",
    ],
)
async def test_provenance_and_audit_are_backend_only(db: Database, tenants: dict, sql: str) -> None:
    """Members (even owners) cannot write research provenance or the memory audit log
    through the Data API; only the backend's service role records them."""
    with pytest.raises(DBAPIError, match="permission denied"):
        await q(db, tenants["owner_a"], sql, a=tenants["a"])


async def test_profile_email_follows_auth(db: Database, tenants: dict, superuser) -> None:  # noqa: ANN001
    uid = tenants["owner_a"]
    with pytest.raises(DBAPIError, match="permission denied"):
        await q(db, uid, "update profiles set email = 'ceo@victim.example' where id = :u", u=uid)
    await q(db, uid, "update profiles set full_name = 'Ada' where id = :u", u=uid)
    await superuser.execute("update auth.users set email = 'new@acme.example' where id = $1", uid)
    row = await superuser.fetchrow("select email, full_name from profiles where id = $1", uid)
    assert (row["email"], row["full_name"]) == ("new@acme.example", "Ada")


# --- Session mechanics ------------------------------------------------------------------


async def test_backend_role_has_no_direct_table_access(db: Database, tenants: dict) -> None:
    async with db.engine.connect() as conn:
        with pytest.raises(DBAPIError, match="permission denied"):
            await conn.execute(text("select * from companies"))


async def test_anon_role_has_no_access(db: Database, tenants: dict) -> None:
    async with db.engine.connect() as conn, conn.begin():
        await conn.execute(text("select set_config('role', 'anon', true)"))
        with pytest.raises(DBAPIError, match="permission denied"):
            await conn.execute(text("select * from companies"))


async def test_tenant_context_does_not_leak_across_pooled_connections(
    db: Database, tenants: dict
) -> None:
    await q(db, tenants["owner_a"], "select 1")
    for _ in range(3):  # pool_size=2: exercise reused connections
        async with db.engine.connect() as conn:
            row = (
                await conn.execute(
                    text(
                        "select current_user, "
                        "coalesce(current_setting('request.jwt.claims', true), '')"
                    )
                )
            ).one()
            assert row == ("app_backend", "")


async def test_removed_creator_loses_access(
    db: Database, tenants: dict, superuser: asyncpg.Connection
) -> None:
    # Creator adds a second owner, then leaves: created_by must not grant access.
    second = await create_auth_user(superuser)
    await q(
        db,
        tenants["owner_b"],
        "insert into company_members (company_id, user_id, role) values (:b, :u, 'owner')",
        b=tenants["b"],
        u=second,
    )
    await q(
        db, tenants["owner_b"], "delete from company_members where user_id=:u", u=tenants["owner_b"]
    )
    assert await q(db, tenants["owner_b"], "select * from companies") == []
    assert len(await q(db, second, "select * from companies")) == 1


async def test_memory_bank_id_cannot_be_set_on_insert(db: Database, tenants: dict) -> None:
    with pytest.raises(DBAPIError, match="permission denied"):
        await q(
            db,
            tenants["outsider"],
            "insert into companies (name, industry, memory_bank_id) values ('x', 'y', 'bank')",
        )


async def test_service_role_can_assign_memory_bank(db: Database, tenants: dict) -> None:
    async with db.service_session() as s:
        await s.execute(
            text("update companies set memory_bank_id = :m where id = :a"),
            {"m": f"company-{tenants['a']}", "a": tenants["a"]},
        )
    rows = await q(db, tenants["viewer"], "select memory_bank_id from companies")
    assert rows == [(f"company-{tenants['a']}",)]
