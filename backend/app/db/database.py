"""Async database access with tenant-scoped transactions.

The backend connects with a privileged login role (Supabase: ``postgres``),
which bypasses RLS. To keep RLS as a second line of defence, every request on
behalf of a user runs inside a transaction that:

  1. sets ``request.jwt.claims`` to the *verified* token claims, so Supabase's
     ``auth.uid()`` resolves to that user, and
  2. switches to the ``authenticated`` role with ``SET LOCAL``-semantics,

exactly as Supabase's own Data API does. Both settings are transaction-local,
so they cannot leak to the next user of a pooled connection.

Service-level work (background jobs) uses ``service_session``, which runs as
``service_role``; that code must enforce company scoping itself.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Integration, Settings
from app.core.security import CurrentUser

_SET_TENANT = text(
    "select set_config('request.jwt.claims', :claims, true), "
    "set_config('role', 'authenticated', true)"
)
_SET_SERVICE = text("select set_config('role', 'service_role', true)")


class Database:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine
        self._sessions = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)

    @classmethod
    def from_settings(cls, settings: Settings) -> Database:
        settings.require(Integration.DATABASE)
        assert settings.database_url is not None  # noqa: S101
        server_settings = {
            "statement_timeout": str(settings.database_statement_timeout_ms),
            "application_name": "businessedge-backend",
        }
        connect_args: dict[str, object] = {"server_settings": server_settings}
        if settings.database_pooler_mode == "transaction":
            # Supavisor/PgBouncer transaction mode cannot reuse prepared statements.
            connect_args |= {
                "statement_cache_size": 0,
                "prepared_statement_name_func": lambda: f"__asyncpg_{uuid.uuid4()}__",
            }
        engine = create_async_engine(
            settings.database_url.get_secret_value(),
            pool_size=settings.database_pool_size,
            max_overflow=settings.database_max_overflow,
            pool_pre_ping=True,
            connect_args=connect_args,
        )
        return cls(engine)

    @asynccontextmanager
    async def tenant_session(self, user: CurrentUser) -> AsyncIterator[AsyncSession]:
        """A transaction in which RLS applies as ``user``. Commits on success."""
        async with self._sessions() as session, session.begin():
            await session.execute(_SET_TENANT, {"claims": json.dumps(user.claims)})
            yield session

    @asynccontextmanager
    async def service_session(self) -> AsyncIterator[AsyncSession]:
        """A transaction as ``service_role`` (bypasses RLS). Backend jobs only."""
        async with self._sessions() as session, session.begin():
            await session.execute(_SET_SERVICE)
            yield session

    async def ping(self) -> bool:
        async with self.engine.connect() as conn:
            return (await conn.execute(text("select 1"))).scalar_one() == 1

    async def dispose(self) -> None:
        await self.engine.dispose()
